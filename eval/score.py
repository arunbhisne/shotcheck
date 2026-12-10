"""The Scorer (Step 9): marks a run's flags against the reviewer's own answers.

Usage:  python eval/score.py --run RUN [--path fixed|head_qa|chosen]

A problem counts as caught only when the AI flagged the SAME ingredient and the same
kind (extra or missing) that the reviewer named. Results are "x of n" with a 95% range
(Wilson interval), because about 30 cases can't support a precise rate.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from engine.config import load_settings  # noqa: E402
from engine.core import CaseStore, TestSet  # noqa: E402


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def fmt(k: int, n: int) -> str:
    if n == 0:
        return "0 of 0"
    lo, hi = wilson(k, n)
    return f"{k} of {n} (likely between {lo:.0%} and {hi:.0%})"


def flags_for(store: CaseStore, cid: str, path: str) -> list[dict] | None:
    if path == "chosen":
        path = (store.load(cid, "choice.json") or {}).get("chosen", "fixed")
    return store.load(cid, f"flags.{path}.json")


def totals_for(store: CaseStore, cid: str, path: str) -> dict:
    """Full cost and time of one path on one case: the core steps plus that path's investigation
    (cache hits at their original cost), plus the Head QA's own turns [estimated] for its path."""
    if path == "chosen":
        path = (store.load(cid, "choice.json") or {}).get("chosen", "fixed")
    t = store.load(cid, "totals.fixed.json") or {}
    core = t.get("core", {})
    if path == "head_qa":
        st = store.load(cid, "head_qa_state.json") or {}
        inv = st.get("inv", {})
        agent = st.get("agent", {}).get("cost_usd", 0)
        ev_dir = store.run_dir / cid / "evidence"
        hunts = [json.loads(p.read_text()) for p in ev_dir.glob("head_qa.E*.json")] if ev_dir.exists() else []
        hunts = [h for h in hunts if h.get("type") == "hunt"]
        return {"cost_usd": core.get("cost_usd", 0) + inv.get("cost_usd", 0) + agent, "seconds": core.get("seconds", 0) + inv.get("seconds", 0),
                "hunts": len(hunts), "hunts_pass2_changed": sum(1 for h in hunts if h.get("pass2_changed"))}
    inv = t.get("fixed", {})
    return {"cost_usd": core.get("cost_usd", 0) + inv.get("cost_usd", 0), "seconds": core.get("seconds", 0) + inv.get("seconds", 0),
            "hunts": t.get("hunts", 0), "hunts_pass2_changed": t.get("hunts_pass2_changed", 0)}


def score(run: str, path: str = "fixed", settings=None) -> dict:
    s = settings or load_settings()
    ts = TestSet(s.test_set_dir)
    store = CaseStore(s.runs_dir, run)
    answers = json.loads((s.test_set_dir / "answers" / "answers.json").read_text())["answers"]
    review = json.loads((store.run_dir / "review.json").read_text())["decisions"] if (store.run_dir / "review.json").exists() else {}
    rows, problems, caught, sent_to_person = [], 0, 0, 0
    match_photos = match_flagged = mismatch_photos = mismatch_caught = 0
    wrong_flags = total_flags = 0
    costs, secs, hand_secs = [], [], []
    hunts = hunts_changed = 0
    failures = []
    for case in ts.cases():
        cid = case["case_id"]
        st = store.load(cid, "status.json", {}) or {}
        a = answers.get(cid)
        status = st.get("status", "missing")
        if a:
            hand_secs.append(a.get("seconds", 0))
        row = {"case_id": cid, "planted": case.get("planted", False), "status": status, "arun": a["verdict"] if a else None}
        if status == "not_run" or status == "missing":
            rows.append(row)
            continue
        flags = flags_for(store, cid, path) or []
        real = [f for f in flags if f["status"] == "flag"]
        unsure = [f for f in flags if f["status"] == "unsure"]
        flagged = {(f["ingredient_id"], f["kind"]) for f in real}
        t = totals_for(store, cid, path)
        costs.append(t["cost_usd"])
        secs.append(t["seconds"])
        hunts += t["hunts"]
        hunts_changed += t["hunts_pass2_changed"]
        row.update(flags=[f"{f['kind']} {f['ingredient']} ({f['severity']})" for f in real],
                   unsure=[f"{f['kind']} {f['ingredient']}" for f in unsure])
        if not a or a["verdict"] == "not_sure":
            row["note"] = "reviewer not sure or no answer: left out of the rates"
            rows.append(row)
            continue
        arun_probs = {(p["ingredient_id"], p["kind"]) for p in a["problems"]}
        total_flags += len(real)
        for f in real:
            if (f["ingredient_id"], f["kind"]) not in arun_probs:
                wrong_flags += 1
                failures.append({"case_id": cid, "should": "no flag on this food", "happened": f"flagged {f['kind']} {f['ingredient']}",
                                 "kind": "false alarm"})
        if status == "couldnt_check":
            row["note"] = "couldn't check: goes to a person, never a pass"
        if a["verdict"] == "matches":
            match_photos += 1
            if real:
                match_flagged += 1
        else:
            mismatch_photos += 1
            got_one = False
            for p in a["problems"]:
                problems += 1
                key = (p["ingredient_id"], p["kind"])
                if key in flagged:
                    caught += 1
                    got_one = True
                else:
                    on_unsure = any(u["kind"] == p["kind"] and u.get("ingredient_id") in (p["ingredient_id"], None) for u in unsure) or status == "couldnt_check"
                    sent_to_person += 1 if on_unsure else 0
                    failures.append({"case_id": cid, "should": f"flag {p['kind']} {p['ingredient_text']}",
                                     "happened": ("sent to a person as unsure" if on_unsure else
                                                  ("flagged something else: " + ", ".join(row["flags"]) if real else "no flag")),
                                     "kind": "missed"})
            if got_one:
                mismatch_caught += 1
        rows.append(row)
    rev = list(review.values())
    out = {
        "run": run, "path": path,
        "catch_rate": {"k": caught, "n": problems, "text": fmt(caught, problems)},
        "sent_to_person": sent_to_person,
        "photos_caught": {"k": mismatch_caught, "n": mismatch_photos, "text": fmt(mismatch_caught, mismatch_photos)},
        "false_alarm_photos": {"k": match_flagged, "n": match_photos, "text": fmt(match_flagged, match_photos)},
        "wrong_flags": {"k": wrong_flags, "n": total_flags},
        "cents_per_photo": round(100 * statistics.mean(costs), 2) if costs else None,
        "seconds_per_photo": round(statistics.mean(secs), 1) if secs else None,
        "by_hand_seconds_per_photo": round(statistics.mean(hand_secs), 1) if hand_secs else None,
        "review_seconds_per_flag": round(statistics.mean(r["seconds"] for r in rev), 1) if rev else None,
        "review": {d: sum(1 for r in rev if r["decision"] == d) for d in ("approve", "reject", "not_sure")},
        "hunts": hunts, "hunts_pass2_changed": hunts_changed,
        "statuses": {k: sum(1 for r in rows if r["status"] == k) for k in ("done", "couldnt_check", "not_run", "missing")},
        "cases": rows, "failures": failures,
    }
    return out


def report(o: dict) -> str:
    lines = [f"# Score: {o['run']} ({o['path']} path)", "",
             f"- **Catch rate, per problem:** {o['catch_rate']['text']}; {o['sent_to_person']} more sent to a person as unsure",
             f"- **Photos with a problem that got a right flag:** {o['photos_caught']['text']}",
             f"- **False alarms, per correct photo:** {o['false_alarm_photos']['text']}",
             f"- **Flags that named a food the reviewer didn't:** {o['wrong_flags']['k']} of {o['wrong_flags']['n']}",
             f"- **Cents per photo:** {o['cents_per_photo']} · **seconds per photo:** {o['seconds_per_photo']}",
             f"- **By hand:** {o['by_hand_seconds_per_photo']} s per photo · **review:** {o['review_seconds_per_flag']} s per flag",
             f"- **Review decisions:** {o['review']}",
             f"- **Hunts:** {o['hunts']}, second pass changed the result in {o['hunts_pass2_changed']}",
             f"- **Cases:** {o['statuses']}", "", "## Case by case", "",
             "| Case | Planted | Status | Reviewer | Flags | Unsure |", "|---|---|---|---|---|---|"]
    for r in o["cases"]:
        lines.append(f"| {r['case_id']} | {'yes' if r['planted'] else ''} | {r['status']} | {r['arun'] or '—'} | "
                     f"{'; '.join(r.get('flags', [])) or '—'} | {'; '.join(r.get('unsure', [])) or '—'} |")
    lines += ["", "## Failures", "", "| Case | Should have | What happened | Kind |", "|---|---|---|---|"]
    for f in o["failures"]:
        lines.append(f"| {f['case_id']} | {f['should']} | {f['happened']} | {f['kind']} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--path", default="fixed", choices=["fixed", "head_qa", "chosen"])
    a = ap.parse_args()
    o = score(a.run, a.path)
    s = load_settings()
    d = s.runs_dir / a.run
    (d / f"score.{a.path}.json").write_text(json.dumps(o, indent=1, ensure_ascii=False))
    md = report(o)
    (d / f"score.{a.path}.md").write_text(md)
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
