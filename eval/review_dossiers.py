"""Write one dossier per reviewed flag: the reviewer's answer and note next to what every step produced.

Usage: python eval/review_dossiers.py --run RUN --out <folder>

Reads SHOTCHECK_PRIVATE_DIR/runs/<run>/review.json and each case folder; writes <case>__<flag>.md files
plus index.md into --out. Everything it reads and writes is private: keep --out inside SHOTCHECK_PRIVATE_DIR.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from engine.config import load_settings  # noqa: E402

_S = load_settings()
runs_dir, test_set_dir = _S.runs_dir, _S.test_set_dir

ANSWER = {"approve": "Right: a real problem", "reject": "Wrong: false alarm", "not_sure": "Not sure"}
SHEET_COLS = ["name_in_recipe", "ingredient_id", "kind", "form", "cooked", "where", "visible", "source", "looks_like", "quote"]


def load(p: Path, default=None):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def table(rows: list[dict], cols: list[str]) -> str:
    cell = lambda v: str(v if v not in (None, "") else "").replace("|", "/").replace("\n", " ")
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    out += ["| " + " | ".join(cell(r.get(c)) for c in cols) + " |" for r in rows]
    return "\n".join(out)


def evidence_text(case: Path, path: str, eids: list[str]) -> list[str]:
    out = []
    for eid in eids:
        e = load(case / "evidence" / f"{path}.{eid}.json")
        if not e:
            continue
        out.append(f"- **{path} {eid}** ({e.get('type')}, region {e.get('region')}, result `{e.get('result')}`, "
                   f"reading `{e.get('reading')}`, food `{e.get('food')}`)")
        if e.get("crop_image"):
            out.append(f"  - close-up: `{case / e['crop_image']}`")
        for a, ans in zip(e.get("asks", []), e.get("answers", [])):
            opts = ", ".join(f"{k}) {v}" for k, v in (a.get("options") or {}).items())
            out.append(f"  - {a.get('label')} [{a.get('type')}]: options {opts} → **{ans}**")
        for w in e.get("what_i_see", []) or []:
            out.append(f"  - saw: {w}")
        if e.get("decoy_answers"):
            out.append(f"  - decoys: {e['decoy_answers']} (clean: {e.get('decoys_clean')})")
        for k in ("tiles", "found", "hits", "summary"):
            if e.get(k):
                out.append(f"  - {k}: {json.dumps(e[k], ensure_ascii=False)[:1500]}")
    return out


def dossier(run: str, key: str, dec: dict) -> tuple[str, str]:
    cid, flag_key = key.split("/", 1)
    case = runs_dir / run / cid
    meta = load(case / "case.json", {})
    recipe = load(test_set_dir / "recipes" / f"{meta.get('target_version')}.json", {})
    photo = next(iter(sorted((test_set_dir / "photos").glob(f"{meta.get('photo')}.*"))), None)
    L = [f"# {cid} · `{flag_key}` · Reviewer: **{ANSWER.get(dec['decision'], dec['decision'])}**", "",
         f"**Reviewer's note:** {dec.get('note') or '(none)'}", "",
         f"- Photo: `{photo}` (open it to look)",
         f"- Recipe version: `{meta.get('target_version')}` · trigger `{meta.get('trigger')}` · source `{meta.get('source')}`",
         f"- Chosen path: {load(case / 'choice.json', {}).get('chosen')} · case file: `{case / 'case_file.md'}`", ""]
    L.append("## The flag, per path")
    for path in ("fixed", "head_qa"):
        for f in load(case / f"flags.{path}.json", []) or []:
            if f.get("flag_key") == flag_key:
                L.append(f"- **{path}** [{f.get('status')}] {f.get('kind')} `{f.get('ingredient')}` severity {f.get('severity')} "
                         f"({f.get('severity_reason')}). Item {f.get('item_n')}, box {f.get('box')}. Recipe line: "
                         f"“{f.get('recipe_line')}”. Sentence: {f.get('sentence')}")
                L += evidence_text(case, path, f.get("evidence_ids", []))
                for v in load(case / f"verdicts.{path}.json", []) or []:
                    if v.get("watch_id") in (f.get("watch_ids") or []):
                        L.append(f"  - verdict {v.get('watch_id')} `{v.get('watch_key')}`: {v.get('verdict')}. {v.get('sentence')}")
    L += ["", "## The recipe from the website (English)", "", "```", recipe.get("english_for_reviewer", "(missing)"), "```", "",
          "German steps:", ""]
    L += [f"{i}. {s}" for i, s in enumerate(recipe.get("steps", []), 1)]
    sheet = load(case / f"sheet.{meta.get('target_version')}.json", {}) or {}
    L += ["", "## Recipe Reader's sheet (what each ingredient should look like at the end)", "",
          table(sheet.get("rows", []), SHEET_COLS)]
    extra = {k: v for k, v in sheet.items() if k not in ("rows",)}
    if extra:
        L += ["", f"Other sheet fields: `{json.dumps(extra, ensure_ascii=False)[:1500]}`"]
    blind = load(case / "blind_look.json", {}) or {}
    L += ["", "## Photo Looker's blind look (never saw the recipe)", "",
          f"Vessels: {json.dumps(blind.get('vessels'), ensure_ascii=False)} · packaging: {blind.get('packaging_visible')} · props: {blind.get('props')}", "",
          table(blind.get("items", []), ["item_n", "name", "could_also_be", "family", "vessel", "where", "description", "unclear_because"])]
    cands = (load(case / "candidates.json", {}) or {}).get("candidates", [])
    L += ["", "## Linker's candidates (possible problems)", "",
          table(cands, ["cand_id", "kind", "item_n", "name", "family", "pair", "maybe"])]
    links = load(case / "links.json") or load(case / "link_table.json")
    if links:
        L += ["", f"Link table: `{json.dumps(links, ensure_ascii=False)[:3000]}`"]
    for path in ("head_qa", "fixed"):
        wl = load(case / f"watch_list.{path}.json", []) or []
        hit = [w for w in wl if w.get("key") == flag_key or flag_key.endswith(str(w.get("ingredient_id"))) or
               (w.get("item_n") is not None and f"item{w.get('item_n')}" in flag_key)]
        if hit:
            L += ["", f"## Watch list ({path}), items for this flag", "",
                  table(hit, ["watch_id", "key", "kind", "origin", "ingredient_id", "item_n", "maybe", "reasons"])]
    return cid, "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    decisions = load(runs_dir / a.run / "review.json", {"decisions": {}})["decisions"]
    index = ["| # | dossier | answer | note (start) |", "|---|---|---|---|"]
    for n, (key, dec) in enumerate(sorted(decisions.items()), 1):
        cid, text = dossier(a.run, key, dec)
        name = key.replace("/", "__").replace(":", "-") + ".md"
        (out / name).write_text(text, encoding="utf-8")
        index.append(f"| {n} | {name} | {ANSWER.get(dec['decision'])} | {(dec.get('note') or '')[:80]} |")
    (out / "index.md").write_text("\n".join(index) + "\n", encoding="utf-8")
    print(f"wrote {len(decisions)} dossiers to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
