"""New check: one person's recipe and dish photo, checked on request, with the progress shown live.

A live check is a normal case in its own small test set (SHOTCHECK_PRIVATE_DIR/live: cases.json, recipes/,
photos/) and its own run ("live"), so every step, the trace and the review data work unchanged.

Ways in, one door: `LiveChecks.create()`. The page posts to /api/checks; the inbox folder (a photo and a
same-named .txt recipe) is read by `watch_inbox`; another system can post to /api/checks too.

How a check runs: one at a time, in arrival order. The AI manager's workflow in n8n is started through its
webhook; if n8n doesn't answer, the rules path checks the photo here, and the result says so.
"""

from __future__ import annotations

import base64
import json
import os
import queue
import re
import shutil
import statistics
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .config import Settings
from .core import CaseStore, TestSet, prepare_photo, word_lists
from .llm import LLM, Request, load_prompt

RUN = "live"
PASTE_PROMPT_VERSION = "v1"
WEBHOOK_PATH = "shotcheck-check"
MIN_SIDE_PX = 480
WAIT_FOR_N8N_S = 20 * 60  # the child workflow's own limit is 15 minutes, then its fallback; this is the last guard
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp")


class LiveError(Exception):
    """A problem the person can fix; the message is shown on the page as written."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------- reading a pasted recipe

def paste_schema() -> dict:
    s = {"type": "string"}
    return {"type": "object", "properties": {
        "title": s, "servings": {"type": "integer"},
        "ingredients": {"type": "array", "items": {"type": "object", "properties": {
            "name": s, "amount": s, "unit": s, "optional": {"type": "boolean"}}, "required": ["name", "amount", "unit"]}},
        "pantry": {"type": "array", "items": s}, "steps": {"type": "array", "items": s},
        "allergens": {"type": "array", "items": s}, "not_a_recipe": {"type": "boolean"}},
        "required": ["title", "servings", "ingredients", "pantry", "steps", "not_a_recipe"]}


def _squash(t: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", str(t).lower()).split())


def paste_problems(parsed: Any, text: str) -> list[str]:
    """Code checks on the copy: every ingredient name and step must be in the pasted text."""
    if not isinstance(parsed, dict):
        return ["the answer isn't an object"]
    if parsed.get("not_a_recipe"):
        return []
    hay = _squash(text)
    probs = [f"ingredient '{i.get('name')}' isn't in the text" for i in parsed.get("ingredients", [])
             if _squash(i.get("name", "")) not in hay]
    for st in parsed.get("steps", []):
        words = _squash(st).split()
        # a step may join lines; its first and last few words must still be there
        if words and (" ".join(words[:4]) not in hay or " ".join(words[-4:]) not in hay):
            probs.append(f"step '{st[:40]}…' isn't in the text")
    return probs


def read_pasted_recipe(llm: LLM, text: str) -> dict:
    text = (text or "").strip()
    if len(text) < 40:
        raise LiveError("Paste the whole recipe: the ingredient list and the method.")
    if len(text) > 20000:
        raise LiveError("That's longer than a recipe. Paste one recipe at a time.")
    res = llm.generate(Request(
        purpose="recipe_paste", model=llm.settings.model_recipe, prompt_name="recipe-paste", prompt_version=PASTE_PROMPT_VERSION,
        system=load_prompt("recipe-paste", PASTE_PROMPT_VERSION), parts=["PASTED TEXT\n" + text], schema=paste_schema(),
        thinking="low", validate=lambda m: paste_problems(m, text), retry_with_errors=True))
    p = res.parsed or {}
    if p.get("not_a_recipe") or not p.get("ingredients") or not p.get("steps"):
        raise LiveError("This doesn't read as a recipe. It needs an ingredient list and the method.")
    return clean_recipe(p)


MAX_FILE_BYTES = 10 * 1024 * 1024


def recipe_file_text(name: str, data: bytes) -> str:
    """The text of an uploaded recipe file: a PDF with a text layer, a Word file (.docx), or plain text.
    The text then goes through read_pasted_recipe, so the word-for-word check still applies."""
    if not data:
        raise LiveError("The file arrived empty. Add it again.")
    if len(data) > MAX_FILE_BYTES:
        raise LiveError("That file is over 10 MB. A recipe file is usually much smaller: export just the recipe page.")
    low = (name or "").lower()
    if low.endswith(".pdf") or data[:5] == b"%PDF-":
        import io

        from pypdf import PdfReader
        try:
            reader = PdfReader(io.BytesIO(data))
            text = "\n".join((pg.extract_text() or "") for pg in reader.pages[:12])
        except Exception:
            raise LiveError("This PDF couldn't be opened. Try saving it again, or paste the recipe text.")
        if len(text.strip()) < 40:
            raise LiveError("This PDF has no text in it, only a picture of the page (a scan). Paste the recipe text instead.")
        return text
    if low.endswith(".docx") or data[:2] == b"PK":
        import io
        import zipfile
        try:
            xml = zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml").decode("utf-8", "replace")
        except Exception:
            raise LiveError("This file couldn't be opened. Use a PDF, a Word file (.docx) or a text file.")
        xml = re.sub(r"</w:p>", "\n", xml)
        return html_unescape(re.sub(r"<[^>]+>", "", xml))
    if low.endswith((".txt", ".md", ".text", ".rtf")) or not low:
        for enc in ("utf-8", "utf-16", "latin-1"):
            try:
                return data.decode(enc)
            except UnicodeDecodeError:
                continue
    raise LiveError("ShotCheck reads recipes from PDF, Word (.docx) and text files.")


def html_unescape(t: str) -> str:
    import html
    return html.unescape(t)


_FOOTNOTE = re.compile(r"(\s*\d{1,2}\)|\*+)\s*$")
_COUNTRIES = re.compile(r"\s+[A-Z]{2}(\s*\|\s*[A-Z]{2})*\s*$")


def tidy_name(name: str) -> str:
    """Drop what recipe cards print after a name but isn't the food: country-of-origin codes ("Zwiebel DE | NL")
    and footnote marks ("Demi-glace 10)", "Salz*")."""
    out = name.strip()
    for _ in range(3):
        nxt = _COUNTRIES.sub("", _FOOTNOTE.sub("", out)).strip()
        if not nxt or nxt == out:
            break
        out = nxt
    return out or name.strip()


def clean_recipe(r: dict) -> dict:
    """The recipe as the page sends it back (after the person's corrections), checked and in the test set's shape."""
    ings = []
    for i in r.get("ingredients") or []:
        name = tidy_name(str(i.get("name", "")))
        if name:
            ings.append({"name": name[:120], "amount": str(i.get("amount", "")).strip()[:20],
                         "unit": str(i.get("unit", "")).strip()[:20], **({"optional": True} if i.get("optional") else {})})
    steps = [str(x).strip()[:2000] for x in r.get("steps") or [] if str(x).strip()]
    if len(ings) < 2:
        raise LiveError("The recipe needs at least two ingredients.")
    if not steps:
        raise LiveError("The recipe needs its method, at least one step.")
    try:
        servings = max(1, min(12, int(r.get("servings") or 2)))
    except (TypeError, ValueError):
        servings = 2
    return {"title": str(r.get("title") or "").strip()[:160] or "Untitled dish", "country": "", "servings": servings,
            "ingredients": ings, "pantry": [tidy_name(str(x))[:60] for x in r.get("pantry") or [] if str(x).strip()],
            "steps": steps, "allergens": [str(x).strip()[:40] for x in r.get("allergens") or [] if str(x).strip()]}


# ---------------------------------------------------------------- the checks

class LiveChecks:
    def __init__(self, s: Settings, llm: LLM, start_n8n: Callable[[str], dict | None] | None = None,
                 fallback: Callable[[str, str], Any] | None = None):
        self.s, self.llm = s, llm
        self.root = s.private_dir / "live"
        for sub in ("recipes", "photos"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        if not (self.root / "cases.json").exists():
            (self.root / "cases.json").write_text(json.dumps({"cases": []}))
        self.ts = TestSet(self.root)
        self.store = CaseStore(s.runs_dir, RUN)
        self.inbox = Path(os.environ.get("SHOTCHECK_INBOX_DIR") or self.root / "inbox")
        self.n8n_url = os.environ.get("SHOTCHECK_N8N_URL", "http://127.0.0.1:5678").rstrip("/")
        self._start_n8n = start_n8n or self._webhook
        self._fallback = fallback
        self._lock = threading.Lock()
        self._qlock = threading.Lock()  # one worker, and each check queued once
        self._q: queue.Queue[str] = queue.Queue()
        self._worker: threading.Thread | None = None

    # ---- creating a check

    def _cases(self) -> list[dict]:
        return self.ts.cases()

    def _save_cases(self, cases: list[dict]) -> None:
        p = self.root / "cases.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"cases": cases}, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)

    def create(self, recipe: dict, image: bytes, source: str = "page") -> dict:
        recipe = clean_recipe(recipe)
        if not image:
            raise LiveError("Add the photo of the dish.")
        if len(image) > 30 * 1024 * 1024:
            raise LiveError("The photo is over 30 MB. Export it smaller and try again.")
        with self._lock:
            cases = self._cases()
            n = max([int(c["case_id"][1:]) for c in cases if re.fullmatch(r"L\d+", c["case_id"])] or [0]) + 1
            cid = f"L{n:03d}"
            pid = f"photo_live_{n:03d}"
            with tempfile.TemporaryDirectory() as td:
                src = Path(td) / "upload"
                src.write_bytes(image)
                try:
                    from PIL import Image as PILImage

                    with PILImage.open(src) as im:
                        w, h = im.size
                except Exception:
                    raise LiveError("This file isn't a photo ShotCheck can open. Use a JPG, PNG or WebP.")
                if min(w, h) < MIN_SIDE_PX:
                    raise LiveError(f"The photo is {w} × {h} pixels. ShotCheck needs at least {MIN_SIDE_PX} pixels on the short side.")
                prepare_photo(src, self.root / "photos", pid)
            version = f"live-{cid}"
            (self.root / "recipes" / f"{version}.json").write_text(
                json.dumps({"version_id": version, **recipe}, ensure_ascii=False, indent=1), encoding="utf-8")
            case = {"case_id": cid, "photo": pid, "target_version": version, "compare_versions": [], "trigger": "sweep",
                    "planted": False, "source": f"live/{source}", "title": recipe["title"], "created_at": _now()}
            self._save_cases(cases + [case])
        self.store.save(cid, "live.json", {"state": "queued", "queued_at": _now(), "source": source})
        with self._qlock:
            if not self._ensure_worker():  # a new worker queues every waiting check, this one included
                self._q.put(cid)
        return case

    # ---- running, one at a time

    def start(self) -> None:
        with self._qlock:
            self._ensure_worker()

    def _ensure_worker(self) -> bool:
        """Start the worker if none is running, queueing every check a restart left waiting or half-way.
        True if it started one. Call with _qlock held."""
        if self._worker and self._worker.is_alive():
            return False
        for c in self._cases():
            st = self.store.load(c["case_id"], "live.json") or {}
            if st.get("state") in ("queued", "running"):
                self._q.put(c["case_id"])
        self._worker = threading.Thread(target=self._work, name="live-checks", daemon=True)
        self._worker.start()
        return True

    def _set(self, cid: str, **kw) -> dict:
        st = {**(self.store.load(cid, "live.json") or {}), **kw}
        self.store.save(cid, "live.json", st)
        return st

    def _work(self) -> None:
        seen: set[str] = set()
        while True:
            cid = self._q.get()
            if cid in seen:  # a check runs once per worker, whatever its outcome
                continue
            seen.add(cid)
            try:
                self.run_one(cid)
            except Exception as e:  # never leave a check spinning: the page shows the reason
                self._set(cid, state="failed", why=f"{type(e).__name__}: {e}", finished_at=_now())

    def run_one(self, cid: str) -> None:
        st = self.store.load(cid, "live.json") or {}
        # the engine restarted while n8n was running this check: wait for that run instead of starting another
        resumed = st.get("state") == "running" and st.get("path") == "head_qa" and bool(st.get("n8n_execution"))
        started, why = (st, "") if resumed else (None, "n8n isn't running, so the rules path checked this photo")
        if not resumed:
            if self.llm.budget.spent() >= self.llm.budget.limit:
                self._set(cid, state="failed", why="money_stop", finished_at=_now())
                return
            self._set(cid, state="running", started_at=_now())
            try:
                started = self._start_n8n(cid)
            except Exception as e:
                started = None
                why = f"The AI manager's workflow in n8n didn't answer ({type(e).__name__}), so the rules path checked this photo"
        if started is not None:
            if not resumed:
                self._set(cid, path="head_qa", n8n_execution=started.get("execution_id"), n8n_workflow=started.get("workflow_id"))
            t0 = time.monotonic()
            while time.monotonic() - t0 < WAIT_FOR_N8N_S:
                if self._finished(cid):
                    break
                time.sleep(2)
            else:
                self._run_fallback(cid, "the AI manager's workflow didn't finish in time")
        else:
            self._set(cid, path="fixed", fallback_why=why)
            self._run_fallback(cid, why)
        status = self.store.load(cid, "status.json") or {}
        state = {"done": "done", "couldnt_check": "couldnt_check"}.get(status.get("status"), "failed")
        self._set(cid, state=state, finished_at=_now(), why=status.get("why", "") if state != "done" else "")

    def _finished(self, cid: str) -> bool:
        return (self.store.load(cid, "status.json") or {}).get("status") in ("done", "couldnt_check", "not_run")

    def _run_fallback(self, cid: str, why: str) -> None:
        if self._fallback:
            self._fallback(cid, why)
            return
        from .head_qa_tools import finish_fallback

        finish_fallback(self.llm, self.store, cid, why, ts=self.ts)

    def _webhook(self, cid: str) -> dict | None:
        import httpx

        r = httpx.post(f"{self.n8n_url}/webhook/{WEBHOOK_PATH}", json={"run": RUN, "case_id": cid}, timeout=10)
        r.raise_for_status()
        body = r.json() if r.content else {}
        return {"execution_id": str(body.get("execution_id") or ""), "workflow_id": body.get("workflow_id") or LIVE_WORKFLOW_ID}

    def n8n_up(self) -> bool:
        import httpx

        try:
            return httpx.get(f"{self.n8n_url}/healthz", timeout=1.5).status_code == 200
        except Exception:
            return False

    # ---- reading a check back

    def case(self, cid: str) -> dict:
        c = next((c for c in self._cases() if c["case_id"] == cid), None)
        if c is None:
            raise KeyError(cid)
        return c

    def typical_minutes(self) -> dict | None:
        """The median time of this computer's own finished checks, measured, never guessed (None before the first)."""
        secs = []
        for c in self._cases():
            st = self.store.load(c["case_id"], "live.json") or {}
            if st.get("state") == "done" and st.get("started_at") and st.get("finished_at"):
                secs.append((datetime.fromisoformat(st["finished_at"]) - datetime.fromisoformat(st["started_at"])).total_seconds())
        if not secs:
            return None
        return {"minutes": max(1, round(statistics.median(secs) / 60)), "from": len(secs)}

    def summary(self, c: dict) -> dict:
        cid = c["case_id"]
        st = self.store.load(cid, "live.json") or {}
        status = self.store.load(cid, "status.json") or {}
        flags = self._flags(cid) if st.get("state") == "done" else []
        return {"case_id": cid, "title": c.get("title", ""), "photo": c["photo"], "created_at": c.get("created_at"),
                "state": st.get("state", "queued"), "path": st.get("path"),
                "flags": sum(1 for f in flags if f["status"] == "flag"),
                "unsure": sum(1 for f in flags if f["status"] == "unsure"), "why": st.get("why") or status.get("why", "")}

    def recent(self, limit: int = 30) -> list[dict]:
        return [self.summary(c) for c in reversed(self._cases()[-limit:])]

    def _chosen(self, cid: str) -> str:
        return (self.store.load(cid, "choice.json") or {}).get("chosen") or "fixed"

    def _flags(self, cid: str) -> list[dict]:
        return self.store.load(cid, f"flags.{self._chosen(cid)}.json") or []

    def progress(self, cid: str) -> dict:
        from .trace import timeline

        c = self.case(cid)
        st = self.store.load(cid, "live.json") or {}
        d = self.store.run_dir / cid
        events = timeline(d) if d.exists() else []
        look = self.store.load(cid, "blind_look.json") or {}
        path = st.get("path") or "head_qa"
        names = Names(look, self.store.load(cid, "watch_list.json") or [], self.store.load(cid, "watch_list.head_qa.json") or [])
        stages = stages_for(path, events)
        feed = [h for h in (humanize(e, names) for e in events) if h][-8:]
        focus = None
        for e in reversed(events):
            m = re.search(r"item[: ](\d+)", e.get("what", "")) if e["step"] in ("check", "manager") else None
            if m:
                focus = int(m.group(1))
                break
        ahead = 0
        if st.get("state") == "queued":
            ahead = sum(1 for x in self._cases() if x["case_id"] < cid
                        and (self.store.load(x["case_id"], "live.json") or {}).get("state") in ("queued", "running"))
        return {"case_id": cid, "title": c.get("title", ""), "photo": c["photo"], "state": st.get("state", "queued"),
                "path": path, "queued_at": st.get("queued_at"), "started_at": st.get("started_at"), "finished_at": st.get("finished_at"),
                "why": st.get("why", ""), "fallback_why": st.get("fallback_why", ""), "ahead": ahead,
                "n8n": self._n8n_link(st), "stages": stages, "feed": feed, "focus_item": focus,
                "items": [{"n": i.get("item_n"), "name": i.get("name", ""), "box": i.get("box")} for i in look.get("items", [])]}

    def _n8n_link(self, st: dict) -> str | None:
        if st.get("path") != "head_qa":
            return None
        wf = st.get("n8n_workflow") or LIVE_WORKFLOW_ID
        ex = st.get("n8n_execution")
        return f"{self.n8n_url}/workflow/{wf}/executions/{ex}" if ex else f"{self.n8n_url}/workflow/{wf}/executions"

    def result(self, cid: str, crop_for: Callable[[str, dict], str | None]) -> dict:
        c = self.case(cid)
        st = self.store.load(cid, "live.json") or {}
        status = self.store.load(cid, "status.json") or {}
        chosen = self._chosen(cid)
        recipe = self.ts.recipe(c["target_version"])
        look = self.store.load(cid, "blind_look.json") or {}
        watched = len(self.store.load(cid, f"watch_list.{chosen}.json") or self.store.load(cid, "watch_list.json") or [])
        flags = []
        for f in self._flags(cid):
            flags.append({**f, "crop": crop_for(chosen, f)})
        size = None
        try:
            from PIL import Image as PILImage

            with PILImage.open(self.ts.photo_path(c["photo"])) as im:
                size = list(im.size)
        except Exception:
            pass
        secs = None
        if st.get("started_at") and st.get("finished_at"):
            secs = round((datetime.fromisoformat(st["finished_at"]) - datetime.fromisoformat(st["started_at"])).total_seconds())
        return {"case_id": cid, "title": c.get("title", ""), "photo": c["photo"], "photo_size": size, "state": st.get("state"),
                "chosen": chosen, "path": st.get("path"), "fallback_why": st.get("fallback_why", ""),
                "why": st.get("why") or status.get("why", ""), "seconds": secs, "watched": watched,
                "items_seen": len(look.get("items", [])), "n8n": self._n8n_link(st), "created_at": c.get("created_at"),
                "recipe": {"title": recipe.get("title"), "servings": recipe.get("servings"), "ingredients": recipe.get("ingredients", []),
                           "pantry": recipe.get("pantry", []), "steps": recipe.get("steps", [])},
                "flags": flags, "model": self.llm.settings.model_vision}

    # ---- the inbox folder

    def scan_inbox(self, read: Callable[[str], dict] | None = None) -> list[str]:
        """Each photo with a same-named .txt recipe becomes a check; both move to done/ (or failed/, with the reason)."""
        if not self.inbox.exists():
            self.inbox.mkdir(parents=True, exist_ok=True)
            return []
        made = []
        for img in sorted(p for p in self.inbox.iterdir() if p.suffix.lower() in IMAGE_EXT):
            txt = img.with_suffix(".txt")
            if not txt.exists() or time.time() - max(img.stat().st_mtime, txt.stat().st_mtime) < 2:
                continue  # wait for the pair, and for both to finish copying
            try:
                recipe = (read or (lambda t: read_pasted_recipe(self.llm, t)))(txt.read_text(encoding="utf-8", errors="replace"))
                case = self.create(recipe, img.read_bytes(), source="inbox")
                dest = self.inbox / "done"
                tag = case["case_id"]
                made.append(tag)
            except Exception as e:
                dest = self.inbox / "failed"
                tag = "failed"
                dest.mkdir(parents=True, exist_ok=True)
                (dest / f"{img.stem}.why.txt").write_text(str(e) + "\n", encoding="utf-8")
            dest.mkdir(parents=True, exist_ok=True)
            for p in (img, txt):
                shutil.move(str(p), str(dest / (f"{tag}-{p.name}" if tag != "failed" else p.name)))
        return made

    def watch_inbox(self, every_s: float = 3.0) -> threading.Thread:
        def loop():
            while True:
                try:
                    self.scan_inbox()
                except Exception:
                    pass
                time.sleep(every_s)

        t = threading.Thread(target=loop, name="live-inbox", daemon=True)
        t.start()
        return t


LIVE_WORKFLOW_ID = "shotcheckLive0001"


def decode_image(data_url: str) -> bytes:
    if not data_url:
        return b""
    b64 = data_url.split(",", 1)[1] if data_url.startswith("data:") else data_url
    try:
        return base64.b64decode(b64, validate=False)
    except Exception:
        raise LiveError("The file didn't arrive whole. Add it again.")


# ---------------------------------------------------------------- progress, in words a person reads

STAGES = {
    "head_qa": [("recipe", "Reading the recipe"), ("photo", "Looking at the photo"), ("link", "Matching the photo to the recipe"),
                ("manager", "The AI manager checks each item"), ("rules", "The rules check it again"), ("result", "Writing the result")],
    "fixed": [("recipe", "Reading the recipe"), ("photo", "Looking at the photo"), ("link", "Matching the photo to the recipe"),
              ("rules", "Checking each item"), ("result", "Writing the result")],
}


def stages_for(path: str, events: list[dict]) -> list[dict]:
    has = lambda pred: any(pred(e) for e in events)
    p = lambda e: (e.get("refs") or {}).get("path")
    done = {
        "recipe": has(lambda e: e["step"] == "recipe"),
        "photo": has(lambda e: e["step"] == "photo"),
        "link": has(lambda e: e["step"] == "watch"),
        "manager": has(lambda e: e["step"] == "verdict" and p(e) == "head_qa") or has(lambda e: p(e) == "fixed"),
        "rules": has(lambda e: e["step"] in ("flag", "choice")),
        "result": has(lambda e: e["step"] == "status"),
    }
    watched = {(e.get("refs") or {}).get("watch_id") for e in events if e["step"] == "watch" and p(e) == path}
    looked = {(e.get("refs") or {}).get("watch_id") for e in events if e["step"] == "check" and p(e) == path}
    out, current_found = [], False
    for key, label in STAGES.get(path, STAGES["fixed"]):
        d = done[key]
        state = "done" if d else ("current" if not current_found else "waiting")
        if state == "current":
            current_found = True
        item = {"key": key, "label": label, "state": state}
        if key in ("manager", "rules") and watched and state == "current" and (key == "manager" or path == "fixed"):
            item["count"] = {"done": len(looked & watched), "of": len(watched)}
        out.append(item)
    return out


class Names:
    def __init__(self, look: dict, watch: list[dict], watch_hq: list[dict]):
        self.items = {i.get("item_n"): i.get("name", "") for i in look.get("items", [])}
        self.watch = {w.get("watch_id"): w for w in watch + watch_hq}

    def item(self, n: Any) -> str:
        try:
            n = int(n)
        except (TypeError, ValueError):
            return "an item"
        return self.items.get(n) or f"item {n}"

    def ingredient(self, iid: str) -> str:
        return word_lists().name(iid) if iid else "an ingredient"

    def target(self, watch_id: str | None) -> str:
        w = self.watch.get(watch_id or "")
        if not w:
            return "an item"
        if w.get("kind") == "extra" and w.get("item_n") is not None:
            return f"the {self.item(w['item_n'])}"
        return f"the {self.ingredient(str(w.get('ingredient_id') or ''))}"


RESULT_WORDS = {"problem_absent": "looks right", "problem_present": "a problem", "unclear": "unclear", "no_conclusion": "unclear",
                "confirmed": "a problem", "dropped": "no problem", "unsure": "unsure"}


def humanize(e: dict, n: Names) -> dict | None:
    """One timeline event as a short line for the progress feed (None: not worth a line)."""
    step, what, refs = e["step"], e.get("what", ""), e.get("refs") or {}
    who = "AI manager" if "AI manager" in e.get("who", "") else ("Rules" if refs.get("path") == "fixed" or e.get("who", "").startswith("rules") else "")
    text = None
    if step == "recipe":
        m = re.search(r": (\d+) foods, (\d+) must be seen", what)
        text = f"Read the recipe: {m.group(1)} foods, {m.group(2)} should show in the photo" if m else "Read the recipe"
    elif step == "photo":
        m = re.search(r"listed (\d+) items", what)
        text = f"Found {m.group(1)} items in the photo, before reading the recipe" if m else "Looked at the photo"
    elif step == "link":
        iid = refs.get("ingredient_id")
        if refs.get("item_n") is not None and iid:
            sure = "same_food" in what
            text = f"{n.item(refs['item_n']).capitalize()} {'is' if sure else 'could be'} the {n.ingredient(iid)}"
        elif iid:
            text = f"Not seen yet: the {n.ingredient(iid)}"
    elif step == "manager":
        tool = what.split(" ", 1)[0]
        res = next((RESULT_WORDS[k] for k in RESULT_WORDS if what.endswith(k)), "")
        wid = None
        m = re.search(r'"watch_id": "(W\d+)"', what)
        wid = refs.get("watch_id") or (m.group(1) if m else None)
        t = n.target(wid)
        text = {"start_case": "Started the check",
                "zoom_check": f"Zoomed in on {t}", "hunt": f"Searched the whole plate for {t}",
                "second_opinion": f"Asked for a second opinion on {t}", "settle": f"Took one more look to settle {t}",
                "compare_sheets": "Compared the recipe versions", "submit_verdicts": "Handed in its decisions"}.get(tool)
        if text and res and tool not in ("start_case", "submit_verdicts", "compare_sheets"):
            text += f": {res}"
    elif step == "check" and refs.get("path") == "fixed":
        res = next((RESULT_WORDS[k] for k in RESULT_WORDS if what.endswith(k)), "")
        kind = "Searched the plate for" if "plate" in e.get("who", "") else "Close-up on"
        text = f"{kind} {n.target(refs.get('watch_id'))}" + (f": {res}" if res else "")
    elif step == "verdict" and refs.get("path") == "head_qa":
        res = RESULT_WORDS.get(what.rsplit(": ", 1)[-1], "")
        text = f"Decided on {n.target(refs.get('watch_id'))}: {res}" if res else None
    elif step == "look_check":
        m = re.search(r"L\d+ (\w+) of (\w+):.*→ (\w+)", what)
        if m:
            kind = {"cut": "how it's cut", "cooked": "how it's cooked", "colour": "its colour", "count": "how many per plate",
                    "skin": "which side faces up"}.get(m.group(1), m.group(1))
            text = f"Checked {kind}, the {n.ingredient(m.group(2))}: {'matches' if m.group(3) == 'matches' else 'differs'}"
    elif step == "flag":
        m = re.search(r"F\d+ \w+:([\w:]+): (flag|please check)", what)
        if m:
            text = f"{'Flag' if m.group(2) == 'flag' else 'For a person to check'}: the {n.ingredient(m.group(1).split(':')[-1])}"
    elif step == "choice":
        text = "Showing the AI manager's result" if "head_qa" in what else "Showing the rules' result"
    elif step == "status":
        text = "Done"
    if not text:
        return None
    return {"n": e["n"], "at": e["at"], "who": who, "text": text}
