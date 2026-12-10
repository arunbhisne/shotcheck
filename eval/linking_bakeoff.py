"""The linking test: two ways to link photo items to recipe foods, settled by running.

Usage:  python eval/linking_bakeoff.py --look-run runs/RUN --sheets sheets/flash-low/run1

- A, the text Matcher: one text call links the photo step's words to the recipe foods;
  code guard rules keep or downgrade each link.
- B, linking by looking: one photo call answers, for a shuffled list of the recipe's foods,
  their lookalikes and 3 decoys, which numbered photo items each one is.
Each design runs twice with the same-look groups on, then once with them off. A free
reference row: fallback C ("check everything").

Result: A won and is the engine's Linker (`engine.core.link_items`). B's prompt stays in
`prompts/link-look.v1.md` so this comparison can be rerun.

What is measured is the watch list each design leaves: a real problem is missed when the
linking hides it (the item or the food is no longer watched). The decision rule, written
before the run: fewer real problems missed wins; then fewer false checks; then lower cost;
a gap smaller than the run-to-run spread is a tie. The reviewer's answers are the answer key.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from engine.config import load_settings  # noqa: E402
from engine.core import ALLOWED_VISIBLE, TestSet, WordLists, word_lists  # noqa: E402
from engine.llm import LLM, Image, Request, load_prompt  # noqa: E402
from engine.questions import DECOY_POOL  # noqa: E402

LINKS = ("same_food", "looks_same", "could_be", "none")
TEXT_SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {"item_n": {"type": "integer"}, "reason": {"type": "string"},
                       "link": {"type": "string", "enum": list(LINKS)}, "ingredient_id": {"type": "string"}},
        "required": ["item_n", "reason", "link", "ingredient_id"]}}},
    "required": ["items"],
}


def look_schema(letters: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {
            "foods": {"type": "array", "items": {
                "type": "object",
                "properties": {"option": {"type": "string", "enum": letters},
                               "seen": {"type": "string", "enum": ["yes", "no", "cant_tell"]},
                               "items": {"type": "array", "items": {"type": "integer"}}},
                "required": ["option", "seen", "items"]}},
            "none_of_these": {"type": "array", "items": {"type": "integer"}},
            "cant_tell": {"type": "array", "items": {"type": "integer"}},
        },
        "required": ["foods", "none_of_these", "cant_tell"],
    }


@dataclass(frozen=True)
class Check:
    """One entry a linking design leaves on the watch list."""

    kind: str  # "extra" (a photo item) | "missing" (a recipe food) | "pair" (one close-up for both)
    item_n: int | None = None
    ingredient_id: str | None = None


# ---------------------------------------------------------------- shared: links to checks


def recipe_foods(sheet: dict, wl: WordLists) -> list[dict]:
    """Recipe rows a photo item could be: everything delivered, never pantry or unknown IDs."""
    return [r for r in sheet["rows"] if r["visible"] != "not_delivered" and wl.exists(r["ingredient_id"])
            and not wl.is_pantry(r["ingredient_id"])]


def checks_from_links(links: dict[int, tuple[str, str | None]], sheet: dict, look: dict, wl: WordLists) -> list[Check]:
    """links: item_n -> ("linked" | "pair" | "extra", ingredient_id). Missing foods follow from the links."""
    rows = {r["ingredient_id"]: r for r in sheet["rows"]}
    checks, covered = [], set()
    for it in look["items"]:
        n = it["item_n"]
        how, iid = links.get(n, ("extra", None))
        if how == "linked" and iid in rows and rows[iid]["visible"] in ALLOWED_VISIBLE:
            covered.add(iid)
        elif how == "pair" and iid in rows:
            checks.append(Check("pair", n, iid))
            covered.add(iid)
        else:
            checks.append(Check("extra", n, iid if how == "linked" else None))
    for r in sheet["rows"]:
        if r["visible"] == "must_see" and r["ingredient_id"] not in covered:
            checks.append(Check("missing", None, r["ingredient_id"]))
    return checks


def fallback_c(sheet: dict, look: dict) -> list[Check]:
    return [Check("extra", it["item_n"]) for it in look["items"]] + \
           [Check("missing", None, r["ingredient_id"]) for r in sheet["rows"] if r["visible"] == "must_see"]


# ---------------------------------------------------------------- design A: the text Matcher and its guard


def text_request(llm: LLM, sheet: dict, look: dict, wl: WordLists, salt: str) -> Request:
    foods = "\n".join(f"{r['ingredient_id']} | {r['name_in_recipe']} | {r['kind']} | {r['visible']} | main {r['main']} | {r.get('looks_like', '')}"
                      for r in recipe_foods(sheet, wl))
    items = "\n".join(f"{it['item_n']} | {it['name']} | {it['class']} | {it['where']}" for it in look["items"])
    return Request("link_text", llm.settings.model_vision, "link-text", "v1", load_prompt("link-text", "v1"),
                   ["LIST 1, RECIPE FOODS (id | name | kind | visible | main | looks_like)\n" + foods,
                    "LIST 2, PHOTO ITEMS (number | the specialist's words | family | where)\n" + items],
                   TEXT_SCHEMA, "low", raw_dir=llm.settings.private_dir / "linking" / "llm_raw", cache_salt=salt)


def guard(answer: dict, sheet: dict, look: dict, wl: WordLists) -> dict[int, tuple[str, str | None]]:
    """The guard rules: a link stands only when the photo step's own words support it."""
    foods = {r["ingredient_id"] for r in recipe_foods(sheet, wl)}
    items = {it["item_n"]: it for it in look["items"]}
    links: dict[int, tuple[str, str | None]] = {}
    for a in answer.get("items", []):
        n, iid, link = a.get("item_n"), a.get("ingredient_id") or None, a.get("link")
        if n not in items or n in links:
            continue  # an item number that doesn't exist, or a second answer for one item
        if link == "none" or iid not in foods:
            links[n] = ("extra", None)  # rule 4: an ID that isn't the recipe's is dropped
            continue
        words = items[n]["name"]
        named = wl.lookup(words, limit=5)
        if link == "same_food":
            family = items[n]["class"]
            rivals = [f for f in foods if f != iid and wl.class_of(f) == family]
            ok = iid in named or (wl.class_of(iid) == family and not rivals)  # rule 1
        elif link == "looks_same":
            ok = any(wl.same_look(x, iid) for x in named)  # rule 2: only a group the word list holds
        else:
            ok = False
        links[n] = ("linked", iid) if ok else ("pair", iid)  # rule 3: anything unproven is one close-up
    return links


# ---------------------------------------------------------------- design B: linking by looking


def look_options(case_id: str, sheet: dict, look: dict, wl: WordLists) -> list[tuple[str, str, str]]:
    """(letter, shown name, what it is: an ingredient ID or 'decoy:<name>'), shuffled with a fixed seed."""
    recipe = [r["ingredient_id"] for r in recipe_foods(sheet, wl)]
    opts = list(dict.fromkeys(recipe))
    for f in recipe:
        for l in wl.lookalikes(f):
            if l not in opts and len(opts) < 16:
                opts.append(l)
    seen_classes = {wl.class_of(o) for o in opts} | {it["class"] for it in look["items"]}
    decoys = [d for d in DECOY_POOL if not (ids := wl.lookup(d, limit=1)) or (ids[0] not in opts and wl.class_of(ids[0]) not in seen_classes)]
    rng = random.Random(f"link-look|{case_id}")
    rng.shuffle(decoys)
    entries = [(wl.name(o), o) for o in opts] + [(d, f"decoy:{d}") for d in decoys[:3]]
    rng.shuffle(entries)
    return [(chr(ord("a") + i), shown, what) for i, (shown, what) in enumerate(entries)]


def look_request(llm: LLM, photo: Path, look: dict, options: list[tuple[str, str, str]], salt: str) -> Request:
    items = "\n".join(f"{it['item_n']}: {it['name']}, box {it['box']}" for it in look["items"])
    foods = "\n".join(f"({k}) {shown}" for k, shown, _ in options)
    letters = [k for k, _, _ in options]
    return Request("link_look", llm.settings.model_vision, "link-look", "v1", load_prompt("link-look", "v1"),
                   [Image(photo.read_bytes(), "image/jpeg", "high", "full photo"), "NUMBERED ITEMS\n" + items, "FOODS\n" + foods],
                   look_schema(letters), "low",
                   validate=lambda a: [] if isinstance(a, dict) and {f.get("option") for f in a.get("foods", [])} >= set(letters) else ["answer every letter"],
                   raw_dir=llm.settings.private_dir / "linking" / "llm_raw", cache_salt=salt)


def links_from_look(answer: dict, options: list[tuple[str, str, str]], sheet: dict, look: dict, wl: WordLists):
    """Returns (links, decoy_yes). Only a "yes" claims items; a recipe food left unclaimed stays to be checked."""
    what = {k: w for k, _, w in options}
    foods = {r["ingredient_id"] for r in recipe_foods(sheet, wl)}
    valid = {it["item_n"] for it in look["items"]}
    claims: dict[int, list[str]] = {}
    decoy_yes = False
    for f in answer.get("foods", []):
        w = what.get(f.get("option"))
        if w is None or f.get("seen") != "yes":
            continue
        if w.startswith("decoy:"):
            decoy_yes = True
            continue
        for n in f.get("items", []):
            if n in valid:
                claims.setdefault(n, []).append(w)
    links: dict[int, tuple[str, str | None]] = {}
    for n, ws in claims.items():
        own = [w for w in ws if w in foods]
        other = [w for w in ws if w not in foods]
        # a lookalike the word list says a photo can't tell apart counts as the recipe food
        own += [f for w in other for f in foods if wl.same_look(w, f) and f not in own]
        other = [w for w in other if not any(wl.same_look(w, f) for f in foods)]
        if own and not other:
            links[n] = ("linked", own[0])
        elif own:
            links[n] = ("pair", own[0])
        else:
            links[n] = ("extra", None)
    return links, decoy_yes


# ---------------------------------------------------------------- scoring against the answer key


def real_problems(answer: dict, look: dict, wl: WordLists) -> list[dict]:
    """The answer key's problems; an extra one is tied to the photo items that are that food (by the item IDs of the saved blind looks)."""
    out = []
    for p in answer.get("problems", []):
        iid = p["ingredient_id"]
        items = [it["item_n"] for it in look["items"] if wl.same_look(it.get("ingredient_id"), iid)] if p["kind"] == "extra" else []
        out.append({"kind": p["kind"], "ingredient_id": iid, "items": items})
    return out


def covers(c: Check, p: dict, wl: WordLists) -> bool:
    if p["kind"] == "extra":
        return c.kind in ("extra", "pair") and c.item_n in p["items"]
    return c.kind in ("missing", "pair") and wl.same_look(c.ingredient_id, p["ingredient_id"])


def score(checks: list[Check], problems: list[dict], wl: WordLists) -> dict:
    missed = [f"{p['kind']} {p['ingredient_id']}" for p in problems if not any(covers(c, p, wl) for c in checks)]
    false = [c for c in checks if not any(covers(c, p, wl) for p in problems)]
    return {"missed": missed, "false_checks": len(false), "checks": len(checks), "false": [asdict(c) for c in false]}


# ---------------------------------------------------------------- the run


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--look-run", default="runs/run-1", help="saved run whose blind looks are used")
    ap.add_argument("--sheets", default="sheets/flash-low/run1", help="saved journey sheets (read-recipes)")
    args = ap.parse_args()
    s = load_settings()
    llm = LLM(s)
    ts = TestSet(s.test_set_dir)
    wl_on = word_lists()
    wl_off = WordLists({**wl_on.data, "same_look_groups": {}})
    answers = json.loads((s.test_set_dir / "answers" / "answers.json").read_text(encoding="utf-8"))["answers"]
    cases = []
    for c in ts.cases():
        look = json.loads((s.private_dir / args.look_run / c["case_id"] / "blind_look.json").read_text(encoding="utf-8"))
        sheet = json.loads((s.private_dir / args.sheets / f"{c['target_version']}.json").read_text(encoding="utf-8"))
        cases.append({"case": c, "look": look, "sheet": sheet, "photo": ts.photo_path(c["photo"]),
                      "problems": real_problems(answers.get(c["case_id"], {}), look, wl_on)})
    spent0 = llm.budget.spent()
    rows = []

    def add(design: str, run: str, groups: str, per_case: list[dict], cost: float, seconds: float):
        missed = sum(len(x["missed"]) for x in per_case)
        false = sum(x["false_checks"] for x in per_case)
        rows.append({"design": design, "run": run, "groups": groups, "missed": missed, "false_checks": false,
                     "checks": sum(x["checks"] for x in per_case), "cents_per_photo": round(100 * cost / len(per_case), 3),
                     "seconds_per_photo": round(seconds / len(per_case), 1), "cases": per_case})

    add("fallback C (check everything)", "-", "-", [{"case_id": k["case"]["case_id"], **score(fallback_c(k["sheet"], k["look"]), k["problems"], wl_on)} for k in cases], 0, 0)

    for run, salt, groups in (("1", "", "on"), ("2", "r2", "on"), ("3", "r3", "off")):
        wl = wl_on if groups == "on" else wl_off
        res = llm.generate_many([text_request(llm, k["sheet"], k["look"], wl, salt) for k in cases])
        per, cost, secs = [], 0.0, 0.0
        for k, r in zip(cases, res):
            if isinstance(r, Exception):
                checks, note = fallback_c(k["sheet"], k["look"]), f"failed, fallback C: {r}"
            else:
                checks, note = checks_from_links(guard(r.parsed, k["sheet"], k["look"], wl), k["sheet"], k["look"], wl), ""
                cost, secs = cost + r.cost_usd, secs + r.seconds
            per.append({"case_id": k["case"]["case_id"], **score(checks, k["problems"], wl_on), "note": note,
                        "answer": None if isinstance(r, Exception) else r.parsed})
        add("A: text Matcher + guard", run, groups, per, cost, secs)

        opts = [look_options(k["case"]["case_id"], k["sheet"], k["look"], wl) for k in cases]
        res = llm.generate_many([look_request(llm, k["photo"], k["look"], o, salt) for k, o in zip(cases, opts)])
        per, cost, secs = [], 0.0, 0.0
        for k, o, r in zip(cases, opts, res):
            if isinstance(r, Exception):
                checks, note = fallback_c(k["sheet"], k["look"]), f"failed, fallback C: {r}"
            else:
                links, decoy_yes = links_from_look(r.parsed, o, k["sheet"], k["look"], wl)
                checks = fallback_c(k["sheet"], k["look"]) if decoy_yes else checks_from_links(links, k["sheet"], k["look"], wl)
                note = "a decoy got a yes: fallback C" if decoy_yes else ""
                cost, secs = cost + r.cost_usd, secs + r.seconds
            per.append({"case_id": k["case"]["case_id"], **score(checks, k["problems"], wl_on), "note": note,
                        "options": [f"({a}) {b} = {c}" for a, b, c in o], "answer": None if isinstance(r, Exception) else r.parsed})
        add("B: linking by looking", run, groups, per, cost, secs)

    print(f"# Linking test: {len(cases)} cases, looks from {args.look_run}, sheets from {args.sheets}\n")
    print("| Design | Run | Same-look groups | Real problems missed (of 4) | False checks | Checks | Cents per photo | Seconds per photo |")
    print("|---|---|---|---|---|---|---|---|")
    for r in rows:
        print(f"| {r['design']} | {r['run']} | {r['groups']} | {r['missed']} | {r['false_checks']} | {r['checks']} | {r['cents_per_photo']} | {r['seconds_per_photo']} |")
    print("\n## Missed problems and false checks, case by case\n")
    for r in rows:
        for x in r["cases"]:
            if x["missed"] or x["false_checks"] or x.get("note"):
                print(f"- {r['design']} run {r['run']} ({r['groups']}) {x['case_id']}: missed {x['missed'] or 'none'}; "
                      f"false {[(f['kind'], f['item_n'], f['ingredient_id']) for f in x['false']]}" + (f"; {x['note']}" if x.get("note") else ""))
    out = s.private_dir / "linking" / f"bakeoff-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"rows": rows, "spent_usd": llm.budget.spent() - spent0}, ensure_ascii=False, indent=1, default=str))
    print(f"\nSpent ${llm.budget.spent() - spent0:.4f}. Full answers: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
