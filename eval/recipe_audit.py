"""The recipe-file audit: does each recipe agree with itself? Code only, no AI, no cost.

  python eval/recipe_audit.py      writes SHOTCHECK_PRIVATE_DIR/test-set/recipe-audit.md (for a person)
                                   and recipe-audit.json (for later scoring)

A recipe card can be built wrong before any photo is involved. Per recipe it lists:
- a food in the box that no step uses;
- a step that uses a food that is neither in the box nor a kitchen basic (most useful in the
  last step, which is what the photo shows);
- amounts that don't grow sensibly from 2 to 3 to 4 people: a unit that changes between columns,
  or an amount that shrinks as people are added;
- a title, page address or menu title that names a food the box doesn't have;
- a food listed twice, and either-or rows ("parsley/chives": the box may hold either);
- a box food whose usual allergen the card's allergen list leaves out.

Foods in the steps are found with the word lists' names (whole words, longest first); a word
that is part of a box food's name ("Zwiebel" in "rote Zwiebel") counts as that box food.
Every finding is something for a person to read, not a verdict.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from engine.core import WordLists, _norm, word_lists  # noqa: E402

# words in an ingredient's name that describe it rather than name it
DESCRIBING = set("""rot rote roter rotes grun grune gruner frisch frische frischer frisches bio gewachst ungewachst vegan vegane
veganes getrocknet getrocknete gerostet geroestet geroestete gerostete gehobelt blanchiert leicht glatt klein kleine kleiner gross
grosse natur stuckige stueckige gerieben geriebener vorgekocht mariniert mariniertes ohne stein scheiben in lake vom zubereitung
premium norwegisches gemischte ital art salzreduziert mild milder pikante wurziges wurzige gegart ganz ganze im kuhlbeutel mit und
hello vorw festk sussem susser suss eingelegter des der die das aus fur ca stuck dose packung bund cremiges""".split())

# words in steps that name a dish part the recipe makes itself, not a food from the box
# ("Salat" is a salad, a dish, as often as it is lettuce)
MADE_HERE = {"dressing", "sauce", "dip", "marinade", "gravy", "salat", "salad", "suppe", "soup"}

# foods the steps make from a box food: croutons from bread, chips from tortillas, mash from potatoes
MADE_FROM = {
    "croutons": ("bread", "flatbread", "tortilla"),
    "fries": ("potato", "sweet_potato", "tortilla"),
    "mashed_potato": ("potato",),
    "beef_steak": ("pork_fillet", "chicken_breast", "chicken_thigh", "lamb", "turkey"),  # "Steaks" names a cut
    "breadcrumbs": ("bread",),
}

# generic words a step uses for a box food of that visual family ("Fisch" for "Pangasius")
GENERIC = {"fisch": "fish", "fischfilet": "fish", "fleisch": "meat", "hahnchen": "poultry", "huhn": "poultry",
           "kase": "cheese", "krauter": "leafy_herb", "nudeln": "pasta", "brot": "bread", "garnelen": "seafood",
           "keulen": "poultry", "pilze": "mushroom", "gemuse": None}

# common step words that are part of food names but never name a food ("Ofen" in "Ofenkartoffel")
NOT_FOOD = {"ofen", "salz", "wasser", "rest", "teil", "halb", "seite", "stuck", "dazu", "mitte", "hand", "deckel", "rand",
            "kerne", "blatter", "scheiben", "streifen", "wurfel", "spalten", "halften", "ringe"}

# visual families too broad to say two foods are alike (hummus and a tofu spread are both "sauce")
BROAD = {"unknown", "pantry", "sauce", "spice"}

BASICS = {"oil", "salt", "black_pepper", "sugar", "flour", "water", "butter", "honey", "vinegar", "mustard", "milk", "stock"}

# the card's allergen words, mapped to the word lists' allergen keys
ALLERGEN_WORDS = {
    "milk": ("milch", "laktose"), "fish": ("fisch",), "mustard": ("senf",), "celery": ("sellerie",),
    "nuts": ("schalenfrucht", "schalenfrüchte", "mandel", "haselnuss", "cashew", "walnuss", "pekannuss", "pistazie", "macadamia"),
    "peanuts": ("erdnuss", "erdnüsse"), "sesame": ("sesam",), "soy": ("soja",), "egg": ("ei", "eier"),
    "gluten": ("gluten", "weizen", "dinkel", "gerste", "roggen", "hafer"), "crustaceans": ("krebstier", "krebstiere"),
}


@dataclass
class Finding:
    version_id: str
    kind: str  # unused_box_food, step_food_not_in_box, amounts_dont_scale, name_promises_food, listed_twice, either_or, allergen_not_listed
    food: str
    detail: str
    where: str = ""  # step number, column, title ...
    plating_step: bool = False  # found in the last step, the one the photo shows


def foods_in(text: str, wl: WordLists) -> list[tuple[str, str]]:
    """(food ID, the words that named it) for every word-list name in the text, longest first."""
    words = _norm(re.sub(r"\(.*?\)", "", text)).split()
    out: list[tuple[str, str]] = []
    used: set[int] = set()
    for size in range(min(4, len(words)), 0, -1):
        for i in range(len(words) - size + 1):
            span = set(range(i, i + size))
            if used & span:
                continue
            key = " ".join(words[i:i + size])
            ids = wl._names.get(key) or (wl._names.get(key[:-1]) if key.endswith("s") else None) or []
            if ids:
                used |= span
                out += [(x, key) for x in ids]
    return out


def name_tokens(name: str) -> list[str]:
    return [t for t in _norm(re.sub(r"\(.*?\)", "", name)).split() if len(t) >= 4 and t not in DESCRIBING]


def _lcs(a: str, b: str) -> int:
    """Length of the longest run of letters two words share ("kartoffel" in "Ofenkartoffel" and "Kartoffelpüree")."""
    best, prev = 0, [0] * (len(b) + 1)
    for ca in a:
        cur = [0]
        for j, cb in enumerate(b, 1):
            cur.append(prev[j - 1] + 1 if ca == cb else 0)
            best = max(best, cur[-1])
        prev = cur
    return best


def same_word(a: str, b: str) -> bool:
    """Two German words name the same food: one holds the other ("Feta" in "Fetakäse"), or they share
    a run of 6 or more letters (compounds: "Gemüsebrühe" and "Gemüsebrühpulver")."""
    if a in NOT_FOOD or b in NOT_FOOD:
        return False
    n = _lcs(a, b)
    if n >= 6 or (n >= 4 and n == min(len(a), len(b))):
        return True
    # a compound's head and another's first part: "Hühnerbrühe" and "Brühepulver"
    return any(len(x) >= 5 and (a.endswith(x) or a.startswith(x)) and (b.endswith(x) or b.startswith(x))
               for x in {a[-k:] for k in range(5, len(a))} | {a[:k] for k in range(5, len(a))})


def mentioned(name: str, text_norm: str, wl: WordLists) -> bool:
    """A box food is used by a text if one of its naming words and a word of the text name the
    same food, or the text uses a generic word for its family ("Fisch" for "Pangasius")."""
    words = [w for w in text_norm.split() if len(w) >= 4]
    for t in name_tokens(name):
        if any(same_word(t, w) for w in words):
            return True
    classes = {wl.class_of(i) for i, _ in foods_in(name, wl)}
    return any(GENERIC.get(w) in classes for w in words if GENERIC.get(w))


def covered(word: str, iid: str, names: list[str], ids: set[str], wl: WordLists) -> bool:
    """A food the steps name is in the box or the basics: the same ID, made from a box food, or the
    step's word and a box name name the same food. Foods a photo can't tell apart (sour cream and
    yoghurt) don't count here: on the card itself, naming one for the other is a slip."""
    if iid in ids:
        return True
    if any(src in ids for src in MADE_FROM.get(iid, ())):
        return True
    w = word.replace(" ", "")
    return any(same_word(w, t) for n in names for t in _norm(n).split() + [_norm(n).replace(" ", "")])


AMOUNT = re.compile(r"^\s*([\d.,]+|[½¼¾])\s*([A-Za-zäöüÄÖÜ.]*)")


def amount(text: str) -> tuple[float, str] | None:
    m = AMOUNT.match(text.replace("*", ""))
    if not m:
        return None
    num = {"½": 0.5, "¼": 0.25, "¾": 0.75}.get(m.group(1)) or float(m.group(1).replace(",", "."))
    return num, m.group(2).lower().rstrip(".")


def audit_recipe(r: dict, wl: WordLists, manifest_row: dict | None = None) -> list[Finding]:
    vid = r["version_id"]
    out: list[Finding] = []
    box = [i["name"] for i in r.get("ingredients", [])]
    pantry = list(r.get("pantry", []))
    names = box + pantry
    ids = {iid for n in names for iid, _ in foods_in(n, wl)}
    steps = r.get("steps", [])
    steps_norm = [_norm(s) for s in steps]
    all_steps = " ".join(steps_norm)

    # 1. a box food no step uses
    step_ids = {iid for s in steps for iid, _ in foods_in(s, wl)}
    for n in box:
        own = {iid for iid, _ in foods_in(n, wl)}
        if not mentioned(n, all_steps, wl) and not (own & step_ids):
            out.append(Finding(vid, "unused_box_food", n, "in the box, but no step uses it"))

    # 2. a food the steps use that is neither in the box nor a basic; once per food, at its first step
    seen: set[str] = set()
    for k, s in enumerate(steps, 1):
        for iid, word in foods_in(s, wl):
            if iid in MADE_HERE or word in MADE_HERE or iid == "water" or iid in seen or covered(word, iid, names, ids, wl):
                continue
            seen.add(iid)
            later = [j for j in range(k + 1, len(steps) + 1) if any(x == iid for x, _ in foods_in(steps[j - 1], wl))]
            at = f"step {k}" + (f" (also step {', '.join(map(str, later))})" if later else "")
            plating = k == len(steps) or len(steps) in later
            family = [b for b in ids if wl.class_of(b) == wl.class_of(iid) and wl.class_of(iid) not in BROAD]
            if iid in BASICS or wl.is_pantry(iid):
                kind, detail = "basic_not_listed", f"{at} uses \"{word}\", a kitchen basic the basics list leaves out"
            elif family:
                kind = "named_differently"
                detail = (f"{at} says \"{word}\" ({wl.name(iid)}); the box has "
                          + ", ".join(sorted({n for n in box if any(x in family for x, _ in foods_in(n, wl))})) + " instead")
            else:
                kind, detail = "step_food_not_in_box", f"{at} says \"{word}\", which is neither in the box nor a kitchen basic"
            out.append(Finding(vid, kind, wl.name(iid), detail, at, plating_step=plating))

    # 3. amounts that don't grow sensibly from 2 to 3 to 4 people (cards only)
    for i in r.get("ingredients", []):
        cols = i.get("amounts_by_servings") or {}
        parsed = {k: amount(v) for k, v in cols.items()}
        if len(parsed) < 2 or any(v is None for v in parsed.values()):
            continue
        units = {u for _, u in parsed.values()}
        shown = ", ".join(f"{k} people: {cols[k]}" for k in sorted(cols))
        if len(units) > 1:
            out.append(Finding(vid, "amounts_dont_scale", i["name"], f"the unit changes between columns ({shown})"))
            continue
        vals = [parsed[k][0] for k in sorted(parsed)]
        if any(b < a for a, b in zip(vals, vals[1:])):
            out.append(Finding(vid, "amounts_dont_scale", i["name"], f"the amount shrinks as people are added ({shown})"))
        elif "2" in parsed and "4" in parsed and parsed["2"][0] >= 50 and units & {"g", "ml"} \
                and not 1.5 <= parsed["4"][0] / parsed["2"][0] <= 2.5:
            # small packs (herbs, spice sachets) come in fixed sizes, so only amounts of 50 g or more are compared
            out.append(Finding(vid, "amounts_dont_scale", i["name"],
                               f"4 people get {parsed['4'][0] / parsed['2'][0]:.1f} times the 2-person amount ({shown})"))

    # 4. a title, page address or menu title that names a food the box doesn't have
    sources = [("title", r.get("title", ""))]
    if r.get("page_url"):
        sources.append(("page address", re.sub(r"-[0-9a-f]{12,}$", "", r["page_url"].rstrip("/").split("/")[-1]).replace("-", " ")))
    if manifest_row and manifest_row.get("menu_title"):
        sources.append(("menu title", manifest_row["menu_title"]))
    for where, text in sources:
        for iid, word in foods_in(text, wl):
            if iid in MADE_HERE or word in MADE_HERE or covered(word, iid, names, ids, wl):
                continue
            if wl.class_of(iid) not in BROAD and any(wl.class_of(b) == wl.class_of(iid) for b in ids):
                continue  # a name may use the family word ("French onion" for a box with red onion)
            out.append(Finding(vid, "name_promises_food", wl.name(iid), f"the {where} says \"{word}\", but the box has no {wl.name(iid)}", where))
        # family words inside compounds ("Hähnchensalat"): a title promising chicken when the box has none
        box_classes = {wl.class_of(b) for b in ids} | {c for n in box for w in _norm(n).split() for g, c in GENERIC.items() if c and g in w}
        for w in _norm(text).split():
            for g, cls in GENERIC.items():
                if cls and g in w and cls not in box_classes and not any(f.kind == "name_promises_food" and f.where == where
                                                                         and f.food == cls for f in out):
                    out.append(Finding(vid, "name_promises_food", cls, f"the {where} says \"{w}\" ({cls}), but the box has no {cls}", where))

    # 5. listed twice; either-or rows
    norm_box = [_norm(n) for n in box]
    for n in sorted({n for n in norm_box if norm_box.count(n) > 1}):
        out.append(Finding(vid, "listed_twice", n, "the same ingredient is listed twice"))
    for n in box:
        if "/" in n:
            parts = [p.strip() for p in n.split("/")]
            used = [p for p in parts if mentioned(p, all_steps, wl)]
            note = f"; the steps name only {used[0]}" if len(used) == 1 else ""
            out.append(Finding(vid, "either_or", n, f"an either-or row: the box may hold either food, so the photo may show either{note}"))

    # 6. a box food whose usual allergen the card's list leaves out (cards with an allergen list only)
    listed = " ".join(r.get("allergens", [])).lower()
    if listed:
        for n in box:
            for iid, _ in foods_in(n, wl):
                a = wl.allergen(iid)
                if iid == "pine_nuts":  # not one of the nuts the EU allergen list names (my reading of Annex II)
                    continue
                if a and a in ALLERGEN_WORDS and not any(w in listed for w in ALLERGEN_WORDS[a]):
                    out.append(Finding(vid, "allergen_not_listed", n, f"usually contains {a}, which the card's allergen list doesn't name"))
                    break
    return out


KIND_TITLES = {
    "step_food_not_in_box": "A step uses a food that isn't in the box or the kitchen basics",
    "named_differently": "A step names a food differently from the box (a similar food, not the same one)",
    "unused_box_food": "A food in the box that no step uses",
    "name_promises_food": "The title, page address or menu title names a food the box doesn't have",
    "amounts_dont_scale": "Amounts that don't grow sensibly from 2 to 3 to 4 people",
    "allergen_not_listed": "A box food whose usual allergen the card's list leaves out",
    "listed_twice": "The same ingredient listed twice",
    "basic_not_listed": "A step uses a kitchen basic the basics list leaves out",
    "either_or": "Either-or rows (the box may hold either food)",
}
WHY = {
    "named_differently": "For example, the box list says red onion and the steps say shallot. A cook would likely use what came in the box, but a check that reads the steps expects a different food on the plate.",
    "basic_not_listed": "A small slip: the customer has it at home anyway. Listed so the list of basics can be fixed.",
    "step_food_not_in_box": "The cook can't use what isn't delivered. In the last step it matters most: the photo shows the plated dish, so a check would expect a food the customer never gets.",
    "unused_box_food": "The customer gets it but is never told what to do with it. A check reads it as a food the photo should show.",
    "name_promises_food": "The dish's name is a promise too. A page address can outlive its dish (the address keeps the old name after the recipe changes).",
    "amounts_dont_scale": "Usually a typing slip in one column. Packs that only come in whole pieces explain small jumps, so only a changing unit, a shrinking amount, or a 4-person amount far from double is listed.",
    "allergen_not_listed": "My reading: either the card's list is incomplete or the word list's usual allergen doesn't apply to this product. Worth a look, never a verdict.",
    "listed_twice": "A copy slip on the card.",
    "either_or": "Not a mistake. It means one food may be swapped for another, so a photo showing either is right.",
}


def write_report(findings: list[Finding], recipes: dict[str, dict], out_md: Path) -> str:
    by_kind: dict[str, list[Finding]] = {}
    for f in findings:
        by_kind.setdefault(f.kind, []).append(f)
    lines = [
        "# Recipe-file audit: do the recipe cards agree with themselves?",
        "",
        "*Private: quotes the real recipe cards. Written by `repo/eval/recipe_audit.py` (code only, no AI), "
        f"{len(recipes)} recipe versions read.*",
        "",
        "## Start here",
        "",
        f"- **{len(findings)} findings** in {len({f.version_id for f in findings})} of {len(recipes)} recipes. Each is something to read, not a verdict.",
    ]
    for k in KIND_TITLES:
        if k in by_kind:
            n_plate = sum(f.plating_step for f in by_kind[k])
            lines.append(f"- {KIND_TITLES[k]}: **{len(by_kind[k])}**" + (f" ({n_plate} in the plating step)" if n_plate else ""))
    lines += ["", "How each was found: the steps, title and amounts were compared with the box list and the kitchen basics, "
              "using the word lists' names for foods. A word that is part of a box food's name counts as that food "
              "(\"Zwiebel\" for \"rote Zwiebel\").", ""]
    for k, title in KIND_TITLES.items():
        if k not in by_kind:
            continue
        lines += [f"## {title}", "", WHY[k], "", "| Recipe | Food | What the card says |", "|---|---|---|"]
        for f in sorted(by_kind[k], key=lambda f: (not f.plating_step, f.version_id)):
            short = recipes[f.version_id].get("title", "")[:60]
            mark = " **(plating step)**" if f.plating_step else ""
            lines.append(f"| {f.version_id}<br>{short} | {f.food} | {f.detail}{mark} |")
        lines.append("")
    notes = [(v, n) for v, r in recipes.items() for n in r.get("_collection_notes", [])
             if re.search(r"step|Schritt|ingredient|box|Box|title|trap", n, re.I)]
    if notes:
        lines += ["## Notes from collecting the recipes, for comparison", "",
                  "Written by the collecting session from the recipe web page. The card can differ from the page "
                  "(recipe 41: the note says the last step says yoghurt, but the PDF card says sour cream, so the card agrees with itself).", "",
                  "| Recipe | Note |", "|---|---|"]
        lines += [f"| {v} | {n} |" for v, n in notes] + [""]
    lines += ["## Not checked here", "",
              "- Whether a recipe's two photos (the menu photo and the page photo) show different food: that comes from the test runs.",
              "- Recipes saved from the page data (42 to 56) have no 3- or 4-person columns and no allergen list, so checks 3 and 6 skip them.", ""]
    text = "\n".join(lines)
    out_md.write_text(text, encoding="utf-8")
    return text


def main() -> int:
    from engine.config import load_settings

    root = load_settings().test_set_dir
    wl = word_lists()
    manifest = json.loads((root / "inbox_manifest.json").read_text()) if (root / "inbox_manifest.json").exists() else {}
    by_version = {m["version_id"]: m for m in manifest.values()}
    recipes = {}
    findings: list[Finding] = []
    for p in sorted((root / "recipes").glob("*.json")):
        r = json.loads(p.read_text(encoding="utf-8"))
        r.setdefault("version_id", p.stem)
        r["_collection_notes"] = by_version.get(r["version_id"], {}).get("notes", [])
        recipes[r["version_id"]] = r
        findings += audit_recipe(r, wl, by_version.get(r["version_id"]))
    (root / "recipe-audit.json").write_text(json.dumps([asdict(f) for f in findings], ensure_ascii=False, indent=1), encoding="utf-8")
    write_report(findings, recipes, root / "recipe-audit.md")
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.kind] = counts.get(f.kind, 0) + 1
    print(f"{len(findings)} findings in {len({f.version_id for f in findings})} of {len(recipes)} recipes: {counts}")
    print(f"wrote {root / 'recipe-audit.md'} and recipe-audit.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
