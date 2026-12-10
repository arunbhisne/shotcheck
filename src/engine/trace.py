"""The trace: every step, AI call, check and decision of a photo's case, with who made it and why,
in one timeline that is easy to follow at any time.

Each case folder gets `trace.jsonl`, one event per line, appended as it happens (oldest first):

    {"n": 12, "at": "2026-12-08T17:06:07+00:00", "step": "check", "who": "close-up checker",
     "what": "close-up on item 2 for W1: definite, problem_absent", "why": "", "refs": {"evidence_id": "E1", ...}}

`step` is one of STEPS. `who` names the agent or rule that acted. `refs` holds the IDs that tie events together:
call_id (an AI call: its question and answer are in llm_raw/<raw_file>), evidence_id (a check: evidence/), watch_id,
flag_id, item_n, ingredient_id. Nothing here is new information: the trace adds the order and the links, so any
decision can be followed back in one place.

Readers: `timeline()` gives a case's events; `explain()` walks one flag back to the AI answers it stands on;
`run_index()` lists every decision of a run in one file (`trace_index.jsonl`) to search across photos. The command
`python -m engine trace RUN [CASE] [--flag F1]` prints them; the review page shows a flag's chain.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def evidence_file(path: str, eid: str) -> str:
    """Where one evidence record lives in a case folder. R<n> is a rules-path record the Head QA's
    set borrowed for an item it never investigated; it stays in its own file, fixed.E<n>."""
    return f"evidence/fixed.E{eid[1:]}.json" if eid.startswith("R") else f"evidence/{path}.{eid}.json"


def flag_crop(load, path: str, flag: dict) -> str | None:
    """The close-up to show with a flag: the one taken at the flag's own box, else its first. One flag per food
    can stand for the same food in two spots, and its box is the first spot's."""
    crops = [ev for eid in flag.get("evidence_ids", [])
             if (ev := load(evidence_file(path, eid)) or load(f"evidence/looks.{eid}.json")) and ev.get("crop_image")]
    own = next((ev for ev in crops if flag.get("box") and ev.get("box") == flag["box"]), None)
    return (own or crops[0])["crop_image"] if crops else None


STEPS = ("recipe", "photo", "link", "watch", "ai_call", "check", "manager", "verdict", "flag", "look_check", "choice", "status")
DECISION_STEPS = ("link", "watch", "check", "manager", "verdict", "flag", "look_check", "choice", "status")
WHO = {  # an AI call's purpose, as a person would name the step
    "journey_sheet": "Recipe Reader", "blind_look": "Photo Looker", "link_items": "Linker", "zoom_ask": "close-up checker",
    "zoom_decoy": "close-up checker (trick options)", "zoom_presence": "plate search", "look_ask": "look check",
    "head_qa_turn": "AI manager (Head QA)",
}
_lock = threading.Lock()
_watched: dict[tuple[str, str], set[str]] = {}  # (case folder, path) -> watched items already in the timeline


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def trace(case_dir: Path | None, step: str, who: str, what: str, why: str = "", **refs: Any) -> None:
    """Append one event to the case's timeline. Never fails the case: a trace that can't be written is skipped."""
    if case_dir is None:
        return
    try:
        p = Path(case_dir) / "trace.jsonl"
        with _lock:
            n = sum(1 for _ in p.open(encoding="utf-8")) + 1 if p.exists() else 1
            ev = {"n": n, "at": _now(), "step": step, "who": who, "what": what, "why": why,
                  "refs": {k: v for k, v in refs.items() if v not in (None, "", [], {})}}
            with p.open("a", encoding="utf-8") as f:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------- the hooks: what each saved file means

def on_saved(case_dir: Path, name: str, data: Any) -> None:
    """Called by CaseStore.save: a saved step result becomes timeline events, one per decision in it."""
    if not isinstance(data, (dict, list)):
        return
    path = name.split(".")[1] if name.count(".") == 2 else ""
    if name.startswith("sheet.") and isinstance(data, dict):
        rows = data.get("rows", [])
        trace(case_dir, "recipe", "Recipe Reader", f"plate map for {name[6:-5]}: {len(rows)} foods, "
              f"{sum(1 for r in rows if r.get('visible') == 'must_see')} must be seen")
    elif name == "blind_look.json" and isinstance(data, dict):
        items = data.get("items", [])
        trace(case_dir, "photo", "Photo Looker", f"listed {len(items)} items without seeing the recipe: "
              + "; ".join(f"{it.get('item_n')} {it.get('name', '')}" for it in items))
    elif name == "candidates.json" and isinstance(data, dict):
        for l in data.get("links", []):
            what = (f"item {l.get('item_n')} → {l.get('ingredient_id') or 'nothing'} ({l.get('how')}, {l.get('status')})"
                    if l.get("item_n") else f"{l.get('ingredient_id')}: no photo item shows it ({l.get('status')})")
            trace(case_dir, "link", "Linker" if l.get("how") not in ("cut_small",) else "rule: look-alikes cut small",
                  what, l.get("note") or l.get("reason", ""), item_n=l.get("item_n"), ingredient_id=l.get("ingredient_id"))
    elif name.startswith("watch_list") and isinstance(data, list):
        # the Head QA saves its watch list after every tool call: only an item new to the list (or changed) is an event
        who = {"fixed": "rules", "head_qa": "AI manager (Head QA)"}.get(path, "rules (the standard watch list)")
        key = (str(case_dir), path)
        if key not in _watched:
            _watched[key] = {f"{e['refs'].get('watch_id')}|{e['what']}|{e['why']}" for e in timeline(case_dir)
                             if e["step"] == "watch" and e["refs"].get("path", "") == path}
        for w in data:
            target = f"item {w.get('item_n')}" if w.get("kind") == "extra" else w.get("ingredient_id")
            what, why = f"{w.get('watch_id')}: watch {w.get('kind')} {target}", w.get("why") or w.get("origin", "")
            sig = f"{w.get('watch_id')}|{what}|{why}"
            if sig in _watched[key]:
                continue
            _watched[key].add(sig)
            trace(case_dir, "watch", who, what, why, watch_id=w.get("watch_id"), item_n=w.get("item_n"),
                  ingredient_id=w.get("ingredient_id"), path=path)
    elif name.startswith("verdicts.") and isinstance(data, list):
        who = "AI manager (Head QA)" if path == "head_qa" else "rules"
        for v in data:
            trace(case_dir, "verdict", who, f"{v.get('watch_id')} {v.get('watch_key', '')}: {v.get('verdict')}",
                  v.get("sentence", ""), watch_id=v.get("watch_id"), evidence_ids=v.get("evidence_ids"), path=path)
    elif name.startswith("flags.") and isinstance(data, list):
        for f in data:
            label = {"flag": f"flag, {f.get('severity')}", "unsure": "please check", "note": "grey line"}.get(f.get("status"), f.get("status"))
            trace(case_dir, "flag", "Rule Keeper", f"{f.get('flag_id')} {f.get('flag_key')}: {label}", f.get("severity_reason", ""),
                  flag_id=f.get("flag_id"), watch_ids=f.get("watch_ids"), evidence_ids=f.get("evidence_ids"),
                  ingredient_id=f.get("ingredient_id"), path=path)
    elif name == "looks.json" and isinstance(data, dict):
        for c in data.get("checks", []):
            trace(case_dir, "look_check", "look check", f"{c.get('check_id')} {c.get('kind')} of {c.get('ingredient_id')}: "
                  f"recipe {c.get('expected')}, answers {c.get('answers')} → {c.get('reading')}", c.get("question", ""),
                  evidence_id=c.get("check_id"), ingredient_id=c.get("ingredient_id"))
    elif name == "choice.json" and isinstance(data, dict):
        trace(case_dir, "choice", "Chooser", f"shows the {data.get('chosen')} path", data.get("why", ""))
    elif name == "status.json" and isinstance(data, dict):
        trace(case_dir, "status", "engine", f"case {data.get('status')}: {data.get('flags', 0)} flags, {data.get('unsure', 0)} please check",
              data.get("why", ""))


def on_ai_call(raw_dir: Path | None, rec: dict, raw_file: str) -> None:
    """Called by LLM after every AI call (from the cache or not, failed or not)."""
    if raw_dir is None or Path(raw_dir).name != "llm_raw":
        return
    purpose = rec.get("purpose", "")
    state = "failed" if rec.get("error") and not rec.get("text") else "from the cache" if rec.get("cache_hit") else "answered"
    trace(Path(raw_dir).parent, "ai_call", WHO.get(purpose, purpose), f"{purpose} {state}", rec.get("error") or "",
          call_id=rec.get("call_id"), raw_file=f"llm_raw/{raw_file}.json", model=rec.get("model"), prompt=rec.get("prompt"),
          cost_usd=rec.get("cost_usd"), seconds=round(rec.get("seconds") or 0, 1))


def on_check(case_dir: Path, rec: dict) -> None:
    """Called when a check's evidence is stored (a close-up, a plate search, a second opinion, a settle)."""
    kind = rec.get("type", "")
    who = {"zoom": "close-up checker", "hunt": "plate search", "second_opinion_zoom": "close-up checker (again)",
           "second_opinion_hunt": "plate search (again)"}.get(kind, kind)
    if rec.get("settled"):
        who += ", settle asked by the AI manager"
    where = str(rec.get("region")).replace("item:", "item ") if rec.get("region") else "the plate, 4 tiles"
    answers = rec.get("answers") or rec.get("votes") or ""
    calls = list(rec.get("call_ids") or []) + list((rec.get("recipe_first") or {}).get("call_ids") or [])
    trace(case_dir, "check", who, f"{rec.get('evidence_id')} on {where} for {rec.get('watch_id')}: {rec.get('reading')} → {rec.get('result')}",
          f"answers {answers}" if answers else "", evidence_id=rec.get("evidence_id"), watch_id=rec.get("watch_id"),
          call_ids=[c for c in calls if c], replaces=rec.get("replaces"), path=rec.get("path"))


def on_manager(case_dir: Path, rec: dict) -> None:
    """Called for every AI manager (Head QA) tool call, with the reason it gave."""
    res = rec.get("result") or {}
    got = res.get("error") or res.get("result") or res.get("message") or res.get("budget") or ""
    trace(case_dir, "manager", "AI manager (Head QA)", f"{rec.get('tool')} {json.dumps(rec.get('args') or {}, ensure_ascii=False)} → {got}",
          rec.get("reason", ""), evidence_id=res.get("evidence_id"), watch_id=(rec.get("args") or {}).get("watch_id"))


# ---------------------------------------------------------------- the readers

def timeline(case_dir: Path) -> list[dict]:
    p = Path(case_dir) / "trace.jsonl"
    if not p.exists():
        return []
    # events are appended while the progress page reads: only lines with their newline are complete
    whole = p.read_text(encoding="utf-8").rpartition("\n")[0]
    return [json.loads(l) for l in whole.splitlines() if l.strip()]


def _load(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def explain(case_dir: Path, flag_id: str, path: str | None = None) -> dict:
    """One flag, followed back: the flag, the verdict that made it (who, and their sentence), each check it cites (the
    question's answers), and each AI call behind those checks (model, prompt, the raw answer file). Built from the case's
    own files, so it works for runs from before the trace too."""
    d = Path(case_dir)
    path = path or ((_load(d / "choice.json") or {}).get("chosen") or "fixed")
    flags = _load(d / f"flags.{path}.json") or []
    f = next((x for x in flags if x.get("flag_id") == flag_id), None)
    if f is None:
        return {"error": f"no flag {flag_id} on the {path} path"}
    verdicts = [v for v in (_load(d / f"verdicts.{path}.json") or []) if v.get("watch_id") in (f.get("watch_ids") or [])]
    looks = {c["check_id"]: c for c in (_load(d / "looks.json") or {}).get("checks", [])}
    checks = []
    for eid in dict.fromkeys(list(f.get("evidence_ids") or []) + [e for v in verdicts for e in v.get("evidence_ids", [])]):
        ev = _load(d / evidence_file(path, eid)) or looks.get(eid)
        if ev is None:
            checks.append({"evidence_id": eid, "missing": True})
            continue
        chain = []
        while ev and ev.get("replaces"):  # a second opinion or a settle stands on the check it replaced
            chain.append(ev)
            ev = _load(d / evidence_file("fixed" if eid.startswith("R") else path, ev["replaces"]))
        if ev:
            chain.append(ev)
        for e in chain:
            calls = list(e.get("call_ids") or []) + list((e.get("recipe_first") or {}).get("call_ids") or [])
            checks.append({"evidence_id": e.get("evidence_id") or e.get("check_id"), "type": e.get("type") or f"look check: {e.get('kind')}",
                           "question": e.get("question") or (e.get("asks") or [{}])[0].get("text", "")[:300],
                           "answers": e.get("answers") or e.get("votes"), "reading": e.get("reading"), "result": e.get("result"),
                           "settled": e.get("settled"), "replaces": e.get("replaces"), "crop_image": e.get("crop_image"),
                           "ai_calls": [_call(d, c) for c in calls if c]})
    manager = [t for t in (_jsonl(d / "tool_calls.jsonl")) if (t.get("result") or {}).get("evidence_id") in {c["evidence_id"] for c in checks}
               or (t.get("args") or {}).get("watch_id") in (f.get("watch_ids") or [])] if path == "head_qa" else []
    return {"flag": f, "path": path, "verdicts": [dict(v, decided_by="AI manager (Head QA)" if path == "head_qa" else "rules")
                                                  for v in verdicts],
            "checks": checks, "manager_calls": [{"tool": t["tool"], "reason": t.get("reason"), "args": t.get("args"),
                                                 "at": t.get("at")} for t in manager]}


def _jsonl(p: Path) -> list[dict]:
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def _call(d: Path, call_id: str) -> dict:
    raw = d / "llm_raw"
    hits = sorted(raw.glob(f"{call_id}*.json")) if raw.exists() else []
    if not hits:
        return {"call_id": call_id, "raw_file": None}
    rec = _load(hits[-1]) or {}
    return {"call_id": call_id, "raw_file": f"llm_raw/{hits[-1].name}", "model": rec.get("model"), "prompt": rec.get("prompt"),
            "cache_hit": rec.get("cache_hit", False), "original_call_id": rec.get("original_call_id"),
            "cost_usd": rec.get("cost_usd"), "answer": (rec.get("text") or "")[:400]}


def run_index(run_dir: Path) -> Path:
    """Every decision of every case in a run, one line each, in `trace_index.jsonl` (search it with any text tool)."""
    out = Path(run_dir) / "trace_index.jsonl"
    with out.open("w", encoding="utf-8") as f:
        for d in sorted(p for p in Path(run_dir).iterdir() if p.is_dir()):
            for ev in timeline(d):
                if ev["step"] in DECISION_STEPS:
                    f.write(json.dumps({"case_id": d.name, **ev}, ensure_ascii=False) + "\n")
    return out
