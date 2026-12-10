"""Compare journey sheets from different recipe settings on the decisions that matter: visible and main.

Usage:  python eval/compare_sheets.py --ref runs/RUN --settings flash-low flash-medium

Reference sheets come from a saved run (any case folder holding sheet.<version>.json).
Settings are folders under private/sheets/<setting>/run<k>/<version>.json, written by
`python -m engine read-recipes`. Rows are matched by what a photo can tell apart (the
same-look groups) and, failing that, by the recipe's own name for the ingredient.

The decision rule for the recipe setting (written before the run): the cheapest
setting whose visible and main match the reference wins. A difference smaller than the
gap between two runs of the same setting counts as a tie.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from engine.config import load_settings  # noqa: E402
from engine.core import word_lists  # noqa: E402

DECISIONS = ("visible", "main")


def _bare(name: str) -> str:
    """The recipe's name without a leading amount ("250 g Joghurt" -> "joghurt", made-up)."""
    return re.sub(r"^[\d.,/½¼]+\s*(g|kg|ml|l|stück|stk|el|tl|pck|bund)?\.?\s+", "", name.strip(), flags=re.I).lower()


def pair_rows(a: dict, b: dict) -> list[tuple[str, dict | None, dict | None]]:
    """Rows of two sheets paired by what a photo can tell apart, else by the recipe's own name."""
    wl = word_lists()
    ka = {wl.visual_id(r["ingredient_id"]): r for r in a["rows"]}
    kb = {wl.visual_id(r["ingredient_id"]): r for r in b["rows"]}
    pairs = [(ka[k]["name_in_recipe"], ka[k], kb[k]) for k in ka if k in kb]
    left = {_bare(r["name_in_recipe"]): r for k, r in ka.items() if k not in kb}
    right = {_bare(r["name_in_recipe"]): r for k, r in kb.items() if k not in ka}
    for n in sorted(set(left) | set(right)):
        x, y = left.get(n), right.get(n)
        pairs.append(((x or y)["name_in_recipe"], x, y))
    return pairs


def disagreements(a: dict, b: dict) -> list[tuple[str, str, object, object]]:
    """(recipe name, field, a's value, b's value) for every decision that differs, plus ID differences."""
    wl = word_lists()
    out = []
    for name, x, y in pair_rows(a, b):
        if x is None or y is None:
            out.append((name, "row", "present" if x else "absent", "present" if y else "absent"))
            continue
        if not wl.same_look(x["ingredient_id"], y["ingredient_id"]):
            out.append((name, "ingredient_id", x["ingredient_id"], y["ingredient_id"]))
        for f in DECISIONS:
            if x.get(f) != y.get(f):
                out.append((name, f, x.get(f), y.get(f)))
    return out


def load_ref(ref_dir: Path) -> dict[str, dict]:
    out = {}
    for p in sorted(ref_dir.glob("*/sheet.*.json")):
        out.setdefault(p.name[len("sheet."):-len(".json")], json.loads(p.read_text(encoding="utf-8")))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", required=True, help="a saved run folder under private/, e.g. runs/run-1")
    ap.add_argument("--settings", nargs="+", required=True)
    args = ap.parse_args()
    s = load_settings()
    ref = load_ref(s.private_dir / args.ref)
    print(f"# Recipe settings against {args.ref} on {', '.join(DECISIONS)}\n")
    print("| Setting | Run | Version | Decisions that differ from the reference | ID differences | Seconds | Cents |")
    print("|---|---|---|---|---|---|---|")
    detail: list[str] = []
    for setting in args.settings:
        runs = sorted((s.private_dir / "sheets" / setting).glob("run*"))
        for run in runs:
            for v, rsheet in ref.items():
                p = run / f"{v}.json"
                if not p.exists():
                    continue
                sh = json.loads(p.read_text(encoding="utf-8"))
                d = disagreements(rsheet, sh)
                dec = [x for x in d if x[1] in DECISIONS or x[1] == "row"]
                ids = [x for x in d if x[1] == "ingredient_id"]
                m = sh.get("meta", {})
                print(f"| {setting} | {run.name} | {v} | {len(dec)} | {len(ids)} | {m.get('seconds', 0):.1f} | {100 * m.get('cost_usd', 0):.2f} |")
                for name, f, a, b in d:
                    detail.append(f"- {setting} {run.name} {v}: **{name}** {f}: reference {a} → {b}")
        # run-to-run spread inside the setting
        if len(runs) >= 2:
            for v in ref:
                a, b = runs[0] / f"{v}.json", runs[1] / f"{v}.json"
                if a.exists() and b.exists():
                    d = [x for x in disagreements(json.loads(a.read_text()), json.loads(b.read_text())) if x[1] in DECISIONS or x[1] == "row"]
                    detail.append(f"- spread {setting} {v} (run1 vs run2): {len(d)} decisions differ" +
                                  ("".join(f"; {n} {f}: {x} → {y}" for n, f, x, y in d)))
    print("\n## Every difference\n")
    print("\n".join(detail) or "none")
    return 0


if __name__ == "__main__":
    sys.exit(main())
