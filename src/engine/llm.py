"""The one place the engine talks to Gemini.

Every AI call goes through `LLM.generate`, which:
- checks the money stop before the call ($10 for all AI spend),
- looks in the answer cache first (key: model + prompt version + input),
- retries once on an error or a badly shaped answer, then fails closed,
- saves the raw request and answer with model, prompt version, cost and time,
- records the real spend in a ledger shared by every run.

`LLM.generate_many` runs up to 4 independent calls at the same time and hands the
answers back in the order they were asked.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .trace import on_ai_call
from .config import FALLBACK_CHAIN, FALLBACK_LOCATION, LOCATION_PRICE_FACTOR, PROMPTS_DIR, RESERVE_PER_CALL_USD, Settings

import os

# 4 by default; while Google's shared capacity answers 429, set SHOTCHECK_MAX_CONCURRENT=1 in .env
MAX_CONCURRENT_CALLS = int(os.environ.get("SHOTCHECK_MAX_CONCURRENT", "4"))
RETRY_WAIT_AFTER_BUSY = 20.0  # seconds before the second attempt when the first was a 429
# With Google slow, some calls hung 5 to 10 minutes and ended "503 UNAVAILABLE". A call now stops
# after 150 s (a recipe reading takes up to about a minute) and, like a 429, tries the backup endpoints
CALL_TIMEOUT_MS = 150_000


def busy(e: Exception) -> bool:
    """Google too busy, unavailable, or too slow to answer (504 is Google's own time-out): worth another endpoint."""
    return getattr(e, "code", None) in (429, 503, 504) or "timeout" in type(e).__name__.lower() or "timed out" in str(e).lower()


class CouldntCheck(Exception):
    """An AI step failed twice. The case becomes "couldn't check", never "pass"."""


class BudgetStop(Exception):
    """The money stop tripped. The run pauses until a person decides whether to go on."""


# ---------------------------------------------------------------- inputs


@dataclass(frozen=True)
class Image:
    """An image part. `resolution` is low / medium / high / ultra_high."""

    data: bytes
    mime: str = "image/jpeg"
    resolution: str = "high"
    label: str = ""  # for the raw log only, e.g. "full photo" or "close-up"

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


Part = str | Image


@dataclass
class Request:
    purpose: str  # e.g. "blind_look", "zoom_ask"
    model: str
    prompt_name: str  # e.g. "photo-looker"
    prompt_version: str  # e.g. "v1"
    system: str
    parts: list[Part]
    schema: dict | None = None  # JSON schema for the answer; None means free text
    thinking: str = "low"
    validate: Callable[[Any], list[str]] | None = None  # extra checks; returns problems
    raw_dir: Path | None = None
    retry_with_errors: bool = False  # on retry, tell the model what was wrong
    cache_salt: str = ""  # only in the cache key, never sent: a repeat run of the same input gets a fresh answer


@dataclass
class Result:
    call_id: str
    purpose: str
    model: str
    prompt: str  # "photo-looker.v1"
    text: str
    parsed: Any
    usage: dict
    cost_usd: float  # the full original cost, also on a cache hit
    seconds: float  # the full original time, also on a cache hit
    cache_hit: bool
    attempts: int
    cache_key: str = ""
    extra: dict = field(default_factory=dict)


# ---------------------------------------------------------------- prompts


def load_prompt(name: str, version: str) -> str:
    """Read `prompts/<name>.<version>.md` and return the text inside its ```text block."""
    path = PROMPTS_DIR / f"{name}.{version}.md"
    raw = path.read_text(encoding="utf-8")
    m = re.search(r"```text\n(.*?)\n```", raw, re.S)
    return m.group(1) if m else raw


# ---------------------------------------------------------------- money


def cost_of(usage: dict, model: str, prices: dict[str, dict[str, float]]) -> float:
    p = prices.get(model)
    if p is None:
        raise KeyError(f"no price for model {model!r}; add it to config.PRICES_PER_MTOK")
    prompt = usage.get("prompt_token_count") or 0
    cached = usage.get("cached_content_token_count") or 0
    out = (usage.get("candidates_token_count") or 0) + (usage.get("thoughts_token_count") or 0)
    factor = LOCATION_PRICE_FACTOR.get(usage.get("location", "global"), 1.1)
    return factor * ((prompt - cached) * p["input"] + cached * p["cached_input"] + out * p["output"]) / 1e6


class Budget:
    """All AI spend, across every run, in one append-only ledger file."""

    def __init__(self, ledger: Path, limit_usd: float):
        self.ledger = ledger
        self.limit = limit_usd
        self._lock = threading.Lock()
        self._reserved = 0.0

    def spent(self) -> float:
        if not self.ledger.exists():
            return 0.0
        total = 0.0
        for line in self.ledger.read_text().splitlines():
            if line.strip():
                total += json.loads(line).get("cost_usd", 0.0)
        return total

    def reserve(self, amount: float = RESERVE_PER_CALL_USD) -> None:
        with self._lock:
            spent = self.spent()
            if spent + self._reserved + amount > self.limit:
                raise BudgetStop(
                    f"money stop: spent ${spent:.4f} + in flight ${self._reserved:.2f} "
                    f"+ next call ${amount:.2f} would pass ${self.limit:.2f}"
                )
            self._reserved += amount

    def settle(self, reserved: float, entry: dict) -> None:
        with self._lock:
            self._reserved = max(0.0, self._reserved - reserved)
            self.ledger.parent.mkdir(parents=True, exist_ok=True)
            with self.ledger.open("a") as f:
                f.write(json.dumps(entry) + "\n")

    def release(self, reserved: float) -> None:
        with self._lock:
            self._reserved = max(0.0, self._reserved - reserved)


# ---------------------------------------------------------------- the client


def _strip_fences(text: str) -> str:
    t = text.strip()
    m = re.match(r"^```(?:json)?\s*(.*?)\s*```$", t, re.S)
    return m.group(1) if m else t


def _usage_dict(resp: Any) -> dict:
    u = getattr(resp, "usage_metadata", None)
    if u is None:
        return {}
    keys = (
        "prompt_token_count",
        "cached_content_token_count",
        "candidates_token_count",
        "thoughts_token_count",
        "total_token_count",
    )
    return {k: getattr(u, k, None) for k in keys}


def _part_fingerprint(p: Part) -> Any:
    if isinstance(p, Image):
        return {"image_sha256": p.sha256, "mime": p.mime, "resolution": p.resolution}
    return p


def cache_key(req: Request) -> str:
    blob = json.dumps(
        {
            "model": req.model,
            "prompt": f"{req.prompt_name}.{req.prompt_version}",
            "system": req.system,
            "parts": [_part_fingerprint(p) for p in req.parts],
            "schema": req.schema,
            "thinking": req.thinking,
            **({"salt": req.cache_salt} if req.cache_salt else {}),
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class GeminiTransport:
    """Real calls to Gemini on Vertex AI. Kept separate so tests can swap in a fake."""

    def __init__(self, settings: Settings):
        import google.auth
        from google import genai  # imported here so tests never need credentials

        self._genai = genai
        # The project is named here, so the call never depends on the "quota project" saved in
        # the sign-in file (a fresh sign-in removes it and prints a warning).
        creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"],
                                       quota_project_id=settings.project)
        self.location = settings.location
        self.client = genai.Client(vertexai=True, project=settings.project, location=settings.location, credentials=creds)
        # backup endpoints, tried in order when the one before answers 429 "too busy"
        self.fallbacks = [(loc, genai.Client(vertexai=True, project=settings.project, location=loc, credentials=creds))
                          for loc in FALLBACK_CHAIN if loc != settings.location]
        self.fallback = self.fallbacks[0][1] if self.fallbacks else None
        self.pause = 3.0
        self.sticky_until = 0.0
        self.sticky_location: str | None = None

    def send(self, req: Request, extra_text: str | None = None) -> tuple[str, dict]:
        from google.genai import types

        levels = {
            "low": types.PartMediaResolutionLevel.MEDIA_RESOLUTION_LOW,
            "medium": types.PartMediaResolutionLevel.MEDIA_RESOLUTION_MEDIUM,
            "high": types.PartMediaResolutionLevel.MEDIA_RESOLUTION_HIGH,
            "ultra_high": types.PartMediaResolutionLevel.MEDIA_RESOLUTION_ULTRA_HIGH,
        }
        parts = []
        for p in req.parts:
            if isinstance(p, Image):
                parts.append(
                    types.Part(
                        inline_data=types.Blob(data=p.data, mime_type=p.mime),
                        media_resolution=types.PartMediaResolution(level=levels[p.resolution]),
                    )
                )
            else:
                parts.append(types.Part(text=p))
        if extra_text:
            parts.append(types.Part(text=extra_text))
        cfg: dict[str, Any] = {
            "system_instruction": req.system or None,
            "thinking_config": types.ThinkingConfig(thinking_level=getattr(types.ThinkingLevel, req.thinking.upper())),
        }
        if req.schema is not None:
            cfg["response_mime_type"] = "application/json"
            cfg["response_json_schema"] = req.schema
        cfg["http_options"] = types.HttpOptions(timeout=CALL_TIMEOUT_MS)
        kwargs = dict(model=req.model, contents=[types.Content(role="user", parts=parts)], config=types.GenerateContentConfig(**cfg))
        if self.fallbacks and time.time() < self.sticky_until and self.sticky_location:
            resp, location = self._busy_chain(kwargs, start_at=self.sticky_location)
        else:
            try:
                resp = self.client.models.generate_content(**kwargs)
                location = self.location
            except Exception as e:  # noqa: BLE001
                if not busy(e) or not self.fallbacks:
                    raise
                resp, location = self._busy_chain(kwargs)
        usage = _usage_dict(resp)
        usage["location"] = location
        return resp.text or "", usage

    def _busy_chain(self, kwargs: dict, start_at: str | None = None):
        """Try the backup endpoints in order (US, then EU), in rounds with growing waits,
        and remember the one that answered for 10 minutes."""
        order = list(self.fallbacks)
        if start_at:
            order.sort(key=lambda f: f[0] != start_at)
        last = None
        for wait in (self.pause, 15.0, 45.0):
            time.sleep(wait)
            for loc, client in order:
                try:
                    resp = client.models.generate_content(**kwargs)
                    self.sticky_location, self.sticky_until = loc, time.time() + 600
                    return resp, loc
                except Exception as e:  # noqa: BLE001
                    if not busy(e):
                        raise
                    last = e
        raise last


class LLM:
    def __init__(self, settings: Settings, transport: Any | None = None, budget: Budget | None = None):
        self.settings = settings
        self._transport = transport
        self.budget = budget or Budget(settings.spend_ledger, settings.budget_usd)
        self.cache_dir = settings.cache_dir

    @property
    def transport(self):
        if self._transport is None:
            self._transport = GeminiTransport(self.settings)
        return self._transport

    # ---- cache

    def _cache_get(self, key: str) -> dict | None:
        path = self.cache_dir / f"{key}.json"
        if path.exists():
            return json.loads(path.read_text())
        return None

    def _cache_put(self, key: str, record: dict) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.cache_dir / f".{key}.{uuid.uuid4().hex}.tmp"
        tmp.write_text(json.dumps(record, ensure_ascii=False))
        tmp.replace(self.cache_dir / f"{key}.json")

    # ---- raw log

    def _save_raw(self, req: Request, call_id: str, record: dict) -> None:
        raw_dir = req.raw_dir or (self.settings.private_dir / "llm_raw_misc")
        raw_dir.mkdir(parents=True, exist_ok=True)
        (raw_dir / f"{call_id}.json").write_text(json.dumps(record, ensure_ascii=False, indent=1))
        on_ai_call(req.raw_dir, record, call_id)  # the case's timeline

    # ---- one call

    def _parse(self, req: Request, text: str) -> tuple[Any, list[str]]:
        if req.schema is None:
            return text, (req.validate(text) if req.validate else [])
        try:
            parsed = json.loads(_strip_fences(text))
        except json.JSONDecodeError as e:
            return None, [f"answer is not valid JSON: {e}"]
        problems = req.validate(parsed) if req.validate else []
        return parsed, problems

    def generate(self, req: Request) -> Result:
        key = cache_key(req)
        call_id = f"{req.purpose}-{uuid.uuid4().hex[:10]}"
        prompt_id = f"{req.prompt_name}.{req.prompt_version}"
        hit = self._cache_get(key)
        if hit is not None:
            parsed, problems = self._parse(req, hit["text"])
            if not problems:
                record = {
                    "call_id": call_id,
                    "cache_hit": True,
                    "cache_key": key,
                    "original_call_id": hit["call_id"],
                    "purpose": req.purpose,
                    "model": req.model,
                    "prompt": prompt_id,
                    "cost_usd": hit["cost_usd"],
                    "seconds": hit["seconds"],
                    "at": datetime.now(timezone.utc).isoformat(),
                }
                self._save_raw(req, call_id, record)
                return Result(
                    call_id, req.purpose, req.model, prompt_id, hit["text"], parsed, hit["usage"],
                    hit["cost_usd"], hit["seconds"], True, 0, key,
                )

        if req.model not in self.settings.prices:  # refuse before paying: an unpriced answer can't reach the ledger
            raise CouldntCheck(f"{req.purpose}: no price for model {req.model!r}; add it to config.PRICES_PER_MTOK")
        errors: list[str] = []
        total_cost = 0.0
        total_seconds = 0.0
        for attempt in (1, 2):
            extra = None
            if attempt == 2 and req.retry_with_errors and errors:
                extra = "Your previous answer had these problems. Fix them and answer again:\n- " + "\n- ".join(errors[-1:])
            self.budget.reserve()
            reserved = RESERVE_PER_CALL_USD
            t0 = time.monotonic()
            try:
                text, usage = self.transport.send(req, extra)
            except BudgetStop:
                self.budget.release(reserved)
                raise
            except Exception as e:  # network, quota, model errors
                secs = time.monotonic() - t0
                self.budget.release(reserved)
                errors.append(f"call failed: {type(e).__name__}: {e}")
                total_seconds += secs
                if attempt == 1 and busy(e):
                    time.sleep(RETRY_WAIT_AFTER_BUSY)
                self._save_raw(req, f"{call_id}-a{attempt}", self._record(req, call_id, attempt, key, None, {}, 0.0, secs, errors[-1]))
                continue
            secs = time.monotonic() - t0
            cost = cost_of(usage, req.model, self.settings.prices)
            total_cost += cost
            total_seconds += secs
            self.budget.settle(
                reserved,
                {
                    "at": datetime.now(timezone.utc).isoformat(),
                    "call_id": f"{call_id}-a{attempt}",
                    "purpose": req.purpose,
                    "model": req.model,
                    "prompt": prompt_id,
                    "usage": usage,
                    "cost_usd": cost,
                },
            )
            parsed, problems = self._parse(req, text)
            self._save_raw(
                req, f"{call_id}-a{attempt}",
                self._record(req, call_id, attempt, key, text, usage, cost, secs, "; ".join(problems) or None),
            )
            if not problems:
                self._cache_put(
                    key,
                    {"call_id": call_id, "text": text, "usage": usage, "cost_usd": total_cost, "seconds": total_seconds},
                )
                return Result(call_id, req.purpose, req.model, prompt_id, text, parsed, usage, total_cost, total_seconds, False, attempt, key)
            errors.append("; ".join(problems))
        raise CouldntCheck(f"{req.purpose}: failed twice: {' | '.join(errors)}")

    def _record(self, req, call_id, attempt, key, text, usage, cost, secs, error) -> dict:
        return {
            "call_id": call_id,
            "attempt": attempt,
            "cache_key": key,
            "purpose": req.purpose,
            "model": req.model,
            "prompt": f"{req.prompt_name}.{req.prompt_version}",
            "thinking": req.thinking,
            "system": req.system,
            "parts": [
                {"image_sha256": p.sha256, "mime": p.mime, "resolution": p.resolution, "label": p.label}
                if isinstance(p, Image) else {"text": p}
                for p in req.parts
            ],
            "schema": req.schema,
            "answer_text": text,
            "usage": usage,
            "cost_usd": cost,
            "seconds": round(secs, 3),
            "error": error,
            "at": datetime.now(timezone.utc).isoformat(),
        }

    # ---- several calls at once

    def generate_many(self, reqs: list[Request]) -> list[Result | Exception]:
        """Run independent calls at the same time (at most 4); answers keep the asking order.

        A failed call comes back as its exception in its own slot, so the caller decides
        what that failure means. A money stop is raised once all started calls finish.
        """
        if not reqs:
            return []
        workers = int(os.environ.get("SHOTCHECK_MAX_CONCURRENT", MAX_CONCURRENT_CALLS))
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = [pool.submit(self.generate, r) for r in reqs]
            out: list[Result | Exception] = []
            for f in futures:
                try:
                    out.append(f.result())
                except Exception as e:  # noqa: BLE001 - returned in its slot
                    out.append(e)
        for r in out:
            if isinstance(r, BudgetStop):
                raise r
        return out


def image_from_path(path: Path, resolution: str = "high", label: str = "") -> Image:
    suffix = path.suffix.lower()
    mime = {".png": "image/png", ".webp": "image/webp"}.get(suffix, "image/jpeg")
    return Image(path.read_bytes(), mime, resolution, label)


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()
