"""Compare a new run's real-photo flags with a reviewed run, and carry the reviewer's answers over.

Usage: python eval/carry_review.py --old OLD_RUN --new NEW_RUN [--write]

For each reviewed flag of the old run: does the same flag (same case, same flag key) come back in the
new run, on each path? A flag the reviewer called Wrong that is gone is a false alarm removed; one
called Right that is gone is a catch lost. New flags nobody reviewed are listed. With --write, the
old answers are copied into the new run's review.json for flags that came back unchanged (marked
"carried_from"), so the review page asks only about the new ones. Everything stays in SHOTCHECK_PRIVATE_DIR.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from engine.config import load_settings  # noqa: E402

PATHS = ("fixed", "head_qa")


def load(p: Path, default=None):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def raised(run_dir: Path, case: str, path: str) -> set[str] | None:
    """Flag keys with status "flag" on one path; None when the case has no result on that path."""
    flags = load(run_dir / case / f"flags.{path}.json")
    return None if flags is None else {f["flag_key"] for f in flags if f.get("status") == "flag"}


def compare(runs_dir: Path, old: str, new: str) -> dict:
    reviewed = load(runs_dir / old / "review.json", {"decisions": {}})["decisions"]
    cases = sorted({k.split("/", 1)[0] for k in reviewed})
    out: dict = {"paths": {}, "new_flags": {}, "not_run": []}
    for path in PATHS:
        tally: Counter = Counter()
        for key, d in reviewed.items():
            case, fk = key.split("/", 1)
            now = raised(runs_dir / new, case, path)
            if now is None:
                tally["not run"] += 1
                continue
            tally[(d["decision"], "kept" if fk in now else "gone")] += 1
        out["paths"][path] = {(" ".join(k) if isinstance(k, tuple) else k): v for k, v in tally.items()}
        new_flags = []
        for case in cases:
            now = raised(runs_dir / new, case, path)
            if now is None:
                continue
            new_flags += [f"{case}/{fk}" for fk in sorted(now) if f"{case}/{fk}" not in reviewed]
        out["new_flags"][path] = new_flags
    out["not_run"] = [c for c in cases if all(raised(runs_dir / new, c, p) is None for p in PATHS)]
    return out


def carry(runs_dir: Path, old: str, new: str) -> int:
    """Copy answers for flags raised again (on either path) into the new run's review.json."""
    reviewed = load(runs_dir / old / "review.json", {"decisions": {}})["decisions"]
    target = runs_dir / new / "review.json"
    data = load(target, {"decisions": {}})
    n = 0
    for key, d in reviewed.items():
        case, fk = key.split("/", 1)
        if key in data["decisions"]:
            continue
        if any(fk in (raised(runs_dir / new, case, p) or set()) for p in PATHS):
            data["decisions"][key] = dict(d, carried_from=old)
            n += 1
    target.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--old", required=True)
    ap.add_argument("--new", required=True)
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    runs_dir = load_settings().runs_dir
    print(json.dumps(compare(runs_dir, a.old, a.new), ensure_ascii=False, indent=1))
    if a.write:
        print(f"carried {carry(runs_dir, a.old, a.new)} answers into {a.new}/review.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
