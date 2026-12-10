"""The Head QA and the rules path on the same cases, reported as photo-by-photo differences.

Usage:  python eval/compare_paths.py --run RUN

There is no automatic keep-or-drop bar. The report lists every case where the paths'
choices differed (watch-list additions, regions, hunts, second opinions, verdicts, flags),
both paths' numbers at full cost, the Head QA failure rate, and the planted triage cases
on their own. A "sensible?" column is left for the reviewer to fill in.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from score import fmt, score  # noqa: E402

from engine.config import load_settings  # noqa: E402
from engine.core import CaseStore, TestSet  # noqa: E402


def _evidence(store: CaseStore, cid: str, path: str) -> list[dict]:
    d = store.run_dir / cid / "evidence"
    if not d.exists():
        return []
    return [json.loads(p.read_text()) for p in sorted(d.glob(f"{path}.E*.json"), key=lambda p: int(p.stem.split(".E")[1]))]


def choices(store: CaseStore, cid: str, path: str) -> dict:
    watch = store.load(cid, f"watch_list.{path}.json", []) or []
    ev = _evidence(store, cid, path)
    verdicts = store.load(cid, f"verdicts.{path}.json", []) or []
    flags = store.load(cid, f"flags.{path}.json", []) or []
    return {
        "focus": sorted(f"{w['ingredient_id'] or ''}{'+' + ','.join(w['merged']) if w.get('merged') else ''} ({w['origin']})"
                        for w in watch if w["kind"] == "focus" or w.get("merged")),
        "looks": [f"{e['type']} {e['watch_key']} {e.get('region') if e['type'] == 'zoom' else ''}".strip() for e in ev],
        "hunts": sum(1 for e in ev if e["type"] == "hunt"),
        "second_opinions": sum(1 for e in ev if e["type"].startswith("second_opinion")),
        "verdicts": {v["watch_key"]: v["verdict"] for v in verdicts},
        "flags": sorted(f"{f['kind']} {f['ingredient']} ({f['severity'] or 'unsure'})" for f in flags),
    }


def compare_run(run: str, settings=None) -> dict:
    s = settings or load_settings()
    ts = TestSet(s.test_set_dir)
    store = CaseStore(s.runs_dir, run)
    diffs, fallback, done = [], [], 0
    for case in ts.cases():
        cid = case["case_id"]
        st = store.load(cid, "status.json", {}) or {}
        if st.get("status") != "done":
            continue
        done += 1
        choice = store.load(cid, "choice.json", {}) or {}
        if choice.get("chosen") != "head_qa":
            fallback.append({"case_id": cid, "why": choice.get("why", "")})
        h, f = choices(store, cid, "head_qa"), choices(store, cid, "fixed")
        changed = [k for k in ("focus", "looks", "hunts", "second_opinions", "verdicts", "flags") if h[k] != f[k]]
        if changed or case.get("planted"):
            diffs.append({"case_id": cid, "planted": bool(case.get("planted")), "triage_case": case.get("triage", False),
                          "changed": changed, "head_qa": h, "fixed": f, "chosen": choice.get("chosen")})
    sh, sf = score(run, "head_qa", s), score(run, "fixed", s)
    return {"run": run, "cases_done": done, "head_qa_failures": {"k": len(fallback), "n": done, "text": fmt(len(fallback), done)},
            "fallbacks": fallback, "differences": diffs, "score_head_qa": sh, "score_fixed": sf}


def report(o: dict) -> str:
    sh, sf = o["score_head_qa"], o["score_fixed"]
    L = [f"# {o['run']}: the Head QA and the rules path, photo by photo", "",
         "No automatic bar: the reviewer reads the differences and decides whether the agent stays.", "",
         "## Both paths' numbers (full cost, cache hits charged at their original cost)", "",
         "| | Head QA | Rules path |", "|---|---|---|",
         f"| Catch rate, per problem | {sh['catch_rate']['text']} | {sf['catch_rate']['text']} |",
         f"| False alarms, per correct photo | {sh['false_alarm_photos']['text']} | {sf['false_alarm_photos']['text']} |",
         f"| Flags naming a food the reviewer didn't | {sh['wrong_flags']['k']} of {sh['wrong_flags']['n']} | {sf['wrong_flags']['k']} of {sf['wrong_flags']['n']} |",
         f"| Cents per photo | {sh['cents_per_photo']} | {sf['cents_per_photo']} |",
         f"| Seconds per photo | {sh['seconds_per_photo']} | {sf['seconds_per_photo']} |",
         "", f"**Head QA failure rate (fallback to the rules):** {o['head_qa_failures']['text']}", ""]
    for fb in o["fallbacks"]:
        L.append(f"- {fb['case_id']}: {fb['why']}")
    L += ["", "## Where the paths differed", ""]
    if not o["differences"]:
        L.append("The two paths made the same choices on every case.")
    for d in sorted(o["differences"], key=lambda d: (not d["planted"], d["case_id"])):
        tag = " (planted triage case)" if d["triage_case"] else (" (planted)" if d["planted"] else "")
        L += [f"### {d['case_id']}{tag}: differs in {', '.join(d['changed']) or 'nothing'}", "",
              "| | Head QA | Rules path |", "|---|---|---|"]
        for k in ("focus", "looks", "hunts", "second_opinions", "verdicts", "flags"):
            fmtv = lambda v: "; ".join(v) if isinstance(v, list) else (", ".join(f"{a}: {b}" for a, b in v.items()) if isinstance(v, dict) else str(v))
            L.append(f"| {k.replace('_', ' ')} | {fmtv(d['head_qa'][k]) or '—'} | {fmtv(d['fixed'][k]) or '—'} |")
        L += ["", "Sensible choice by the Head QA? (reviewer) ______", ""]
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    a = ap.parse_args()
    s = load_settings()
    o = compare_run(a.run, s)
    d = s.runs_dir / a.run
    (d / "e002.json").write_text(json.dumps(o, indent=1, ensure_ascii=False))
    md = report(o)
    (d / "e002.md").write_text(md)
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
