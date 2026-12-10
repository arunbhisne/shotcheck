"""The look check: does each main food look the way the recipe says?

The extra and missing checks ask which foods are on the plate. This step asks how a main food looks: its cut, its
count per plate, its colour, whether it is cooked, and which side of a fish fillet faces up. Each detail is
one close-up question, asked twice with the options shuffled, like the other checks. The question never says which
answer the recipe expects (the recipe wall). A flag needs both answers to name something the recipe rules out.
Size isn't asked: one photo has nothing of known size to judge it by. A fillet made twice as large
read "100 to 200 g" in a test, and neither the plate nor the fork told it apart from real photos.

Plain code builds the questions and reads the answers; the vision model only answers them. Both paths share the
result, because nothing here depends on the Head QA's choices.
"""

from __future__ import annotations

import re
from typing import Any

from .core import _norm, box_area, word_lists, WordLists
from .questions import CANT, crop_box, distinct_order, letters, plate_area, seed_for, WatchItem

# the plate map's cut words that leave several pieces (a whole carrot instead of sticks breaks them)
CUT_INTO = {"strips", "slices", "round_slices", "half_moons", "rings", "diced", "chunks", "pieces", "wedges", "quartered",
            "ribbons", "shredded", "grated", "minced", "crumbled", "torn"}
# cooking that browns a food; raw-looking instead is a clear difference (C103). Boiled or steamed is too subtle to ask
BROWNED = {"roasted", "fried", "baked", "grilled", "golden_brown", "charred", "crispy", "glazed", "braised", "breaded"}
# a vegetable only when the oven or grill browns it: fried onion or leek, glazed carrots, braised cabbage can look raw in
# a photo (in test runs a softened onion, a leek and tomatoes were read "raw"); meat never does
VEG_BROWNED = {"roasted", "baked", "grilled", "golden_brown", "charred", "crispy"}
# the plate map's cut words, as a sentence says them ("the recipe says cut into small cubes")
CUT_PHRASE = {"strips": "cut into strips", "slices": "sliced", "round_slices": "cut into round slices", "half_moons": "cut into half-moons",
              "rings": "cut into rings", "diced": "cut into small cubes", "chunks": "cut into chunks", "pieces": "cut into pieces",
              "wedges": "cut into wedges", "quartered": "cut into quarters", "ribbons": "cut into ribbons", "shredded": "shredded",
              "grated": "grated", "minced": "finely chopped", "crumbled": "crumbled", "torn": "torn into pieces"}
COUNTABLE = {"whole", "fillet", "halved", "halved_lengthwise", "halved_across"}
HALVES = {"halved", "halved_lengthwise", "halved_across"}
# foods that come in several colours under one ID (the word list gives red onion and red cabbage their own IDs)
MULTI_COLOUR = {"bell_pepper", "chilli_pepper", "tomato", "cherry_tomato", "zucchini"}
COLOUR_WORDS = {"red": ("rot", "rote", "roter", "rotes", "red", "rood", "rode"),
                "yellow": ("gelb", "gelbe", "gelber", "gelbes", "yellow", "geel", "gele"),
                "green": ("grün", "grüne", "grüner", "grünes", "green", "groen", "groene"),
                "orange": ("orange", "oranje")}
# one piece's weight, to count a portion when the recipe gives only grams: a chicken leg
# quarter is about 250 g, so 500 g for two plates is one leg each
PIECE_G = {"chicken_leg": 250}

SEVERITY = {"cut": "medium", "count": "medium", "colour": "medium", "cooked": "medium", "skin": "low"}


# ---------------------------------------------------------------- facts from the recipe itself


COUNT_UNITS = {"", "stück", "stk", "stuk", "piece", "pieces", "pcs", "x"}


def _amount(row: dict, recipe: dict, wl: WordLists) -> tuple[str, float] | None:
    """The row's own ingredient in the recipe's ingredient list, as ("g", grams) or ("count", pieces delivered): the line
    that names the row's food ("2 Stück Maiskolben" for corn, though the row's own name starts with the garlic),
    else the line named like the row's first part ("Lachsfilet + Öl"). None when it isn't found or has another unit."""
    ings = recipe.get("ingredients", [])
    rid = row["ingredient_id"]
    ing = next((i for i in ings if any(wl.same_look(x, rid) for x in wl.names_in(i.get("name", "")))), None)
    if ing is None:
        first = _norm(re.sub(r"^\s*[\d.,]+\s*(g|kg|ml|stück)\s+", "", (row.get("name_in_recipe") or "").split("+")[0], flags=re.I))
        ing = next((i for i in ings if first and _norm(i.get("name", "")) and (first == _norm(i["name"]) or first in _norm(i["name"])
                                                                            or _norm(i["name"]) in first)), None)
    if ing is None or not ing.get("amount"):
        return None
    unit, amount = (ing.get("unit") or "").strip().lower(), float(ing["amount"])
    return ("g", amount * 1000) if unit == "kg" else ("g", amount) if unit == "g" else ("count", amount) if unit in COUNT_UNITS else None


def skin_side(recipe: dict) -> str | None:
    """Which side of a fish fillet faces up at the end, from the steps: placed skin-side down and never turned, the
    skin is under it (C104's salmon is baked that way). Turned in the pan, the steps don't say how it is
    plated: one seared, turned salmon is served flesh up, another skin up.
    None then, and when the steps don't say."""
    text = recipe.get("english_for_reviewer") or " ".join(recipe.get("steps", []))
    m = re.search(r"skin[- ]side[- ](down|up)", text, re.I)
    if not m:
        return None
    step = re.split(r"\n\s*\d+\.\s", text[m.end():], maxsplit=1)[0]
    turned = re.search(r"\b(turn|flip)", step[:200], re.I)
    first = m.group(1).lower()
    return None if turned else first


def add_recipe_facts(sheet: dict, recipe: dict, wl: WordLists | None = None) -> dict:
    """Put what the recipe says about the finished food on the plate map itself: each
    row's grams per plate, and a fish fillet's skin side. Code reads them; the Recipe Reader's own fields stay."""
    wl = wl or word_lists()
    servings = recipe.get("servings") or sheet.get("servings") or 1
    side = skin_side(recipe)
    for r in sheet.get("rows", []):
        a = _amount(r, recipe, wl)
        if a and a[0] == "g":
            r["grams_per_plate"] = round(a[1] / servings, 1)
        elif a:
            r["count_delivered"] = a[1]  # the recipe's own count: the Reader's pieces_total counts halves for some foods
        if side and wl.class_of(r["ingredient_id"]) == "fish" and r.get("form") == "fillet" and r.get("arrangement") in (None, "not_stated"):
            r["skin_side"] = side
    return sheet


# ---------------------------------------------------------------- the questions


def expected_count(row: dict, servings: int, wl: WordLists) -> int | None:
    """Pieces per plate. From the recipe's own count of what is delivered, a halved food counting its halves: one
    aubergine halved for two plates is one half each, two corn cobs halved for two plates two halves each.
    Else the plate map's pieces over the servings, not for a halved food (the Reader counts the halves for some foods,
    the whole ones for others), or the recipe's grams over one piece's weight. None when it can't be counted."""
    if row.get("form") not in COUNTABLE:
        return None
    halves = row.get("form") in HALVES
    if row.get("count_delivered"):
        q = row["count_delivered"] * (2 if halves else 1) / max(servings, 1)
    elif row.get("pieces_total") and not halves:
        q = row["pieces_total"] / max(servings, 1)
    elif row.get("grams_per_plate") and row["ingredient_id"] in PIECE_G and not halves:
        q = max(1, round(row["grams_per_plate"] / PIECE_G[row["ingredient_id"]]))
    else:
        return None
    per = round(q) if abs(q - round(q)) < 0.01 else None
    return per if per and 1 <= per <= 4 else None


def _colour(row: dict) -> str | None:
    words = re.findall(r"[a-zäöüß]+", (row.get("name_in_recipe") or "").lower())
    return next((c for c, ws in COLOUR_WORDS.items() if any(w in ws for w in words)), None)


def _items_for(rid: str, links: list[dict], look: dict) -> list[dict]:
    """The photo items that are (or could be) this food: linked, or paired for a close-up."""
    ns = {l["item_n"] for l in links if l.get("item_n") and l.get("ingredient_id") == rid and l["status"] in ("linked", "needs_closeup")}
    return [i for i in look.get("items", []) if i["item_n"] in ns]


def look_checks(sheet: dict, look: dict, links: list[dict], wl: WordLists | None = None) -> list[dict]:
    """The questions for one case: only main foods the recipe expects to see, only details the recipe states."""
    wl = wl or word_lists()
    servings = sheet.get("servings") or 1
    plates = [v for v in look.get("vessels", []) if v.get("kind") in ("plate", "bowl", "pan", "board")]
    out: list[dict] = []
    for r in sheet.get("rows", []):
        rid = r["ingredient_id"]
        if not (r.get("main") and r.get("visible") == "must_see" and wl.exists(rid)):
            continue
        items = _items_for(rid, links, look)
        if not items:
            continue
        it = max(items, key=lambda i: box_area(i["box"]))
        name, box = wl.name(rid), crop_box(it["box"])
        base = {"ingredient_id": rid, "item_n": it["item_n"], "region": box}
        if r.get("form") in CUT_INTO:
            out.append({**base, "kind": "cut", "question": f"How is the {name} in the close-up cut?",
                        "options": {"whole": "one whole, uncut piece", "cut": "cut into several pieces"},
                        "flag_if": ["whole"], "expected": CUT_PHRASE[r["form"]]})
        n = expected_count(r, servings, wl)
        if n and len(plates) <= 1:  # two plates in one photo would double every count
            # a fillet sliced for serving is still one fillet (three test cases had counted the slices)
            halves = (" A piece cut in half counts as two pieces." if r.get("form") in HALVES
                      else " One piece cut into slices or parts counts as one piece.")
            opts = {"1": "1", "2": "2", "3": "3", "4": "4", "5plus": "5 or more"}
            out.append({**base, "kind": "count", "region": plate_area(look), "item_n": None,
                        "question": f"How many pieces of {name} are on the plate?{halves}", "options": opts,
                        "flag_if": [k for k in opts if k != str(n)], "expected": f"{n} per plate"})
        if r.get("cooked") in (BROWNED if wl.role(rid) == "protein" else VEG_BROWNED):
            out.append({**base, "kind": "cooked", "question": f"Is the {name} in the close-up raw or cooked?",
                        "options": {"raw": "raw", "cooked": "cooked: roasted, fried, baked or grilled"},
                        "flag_if": ["raw"], "expected": (r.get("cooked") or "").replace("_", " "),
                        "severity": "high" if wl.role(rid) == "protein" else "medium"})
        colour = _colour(r) if rid in MULTI_COLOUR else None
        if colour:
            opts = {c: c for c in COLOUR_WORDS}
            out.append({**base, "kind": "colour", "question": f"What colour is the {name} in the close-up?", "options": opts,
                        "flag_if": [c for c in opts if c != colour], "expected": colour})
        side = {"skin_side_up": "up", "skin_side_down": "down"}.get(r.get("arrangement") or "") or r.get("skin_side")
        if side and wl.class_of(rid) == "fish":
            opts = {"skin": "the skin side", "flesh": "the flesh side"}
            out.append({**base, "kind": "skin", "question": f"Which side of the {name} in the close-up faces up?", "options": opts,
                        "flag_if": ["flesh" if side == "up" else "skin"], "expected": f"skin side {side}"})
    for i, c in enumerate(out, 1):
        c["check_id"] = f"L{i}"
    return out


def look_ask(seed_key: str, check: dict, label: str, avoid: list[list[str]] | None = None) -> dict:
    """One question in the identity-ask format: the options in a seeded order, then "can't tell"."""
    keys = distinct_order(list(check["options"]), seed_for(seed_key, f"looks:{check['kind']}:{check['ingredient_id']}", label), avoid)
    opts = dict(zip(letters(len(keys) + 1), keys + [CANT]))
    shown = {**check["options"], CANT: "can't tell"}
    text = f"Question: {check['question']}\nOptions:\n" + "\n".join(f"({k}) {shown[v]}" for k, v in opts.items())
    return {"label": label, "type": "identity", "options": opts, "text": text, "order": keys}


def read_look(check: dict, a1: str, a2: str) -> str:
    """'differs' when both answers name something the recipe rules out; 'matches' when both name what it states;
    otherwise 'unclear'. One answer is never enough."""
    if a1 in check["flag_if"] and a2 in check["flag_if"]:
        return "differs"
    if a1 not in check["flag_if"] and a2 not in check["flag_if"] and CANT not in (a1, a2):
        return "matches"
    return "unclear"


def run_look_check(inv: Any, sheet: dict, look: dict, links: list[dict]) -> list[dict]:
    """Asks every look question on an Investigation's model and cache (both asks of a check in one batch)."""
    from .llm import Image, Result
    from .questions import read_identity

    out = []
    for c in look_checks(sheet, look, links):
        ask1 = look_ask(inv.seed_key, c, "look1")
        ask2 = look_ask(inv.seed_key, c, "look2", avoid=[ask1["order"]])
        crop = inv.crop(c["region"])
        img = Image(inv._jpeg(crop), "image/jpeg", "high", "close-up")
        full = Image(inv._jpeg(inv.outlined(c["region"])), "image/jpeg", "medium", "full photo, area outlined")
        res = inv._run([inv._ask_req(ask1, full, img), inv._ask_req(ask2, full, img)])
        rec = {**c, "asks": [ask1, ask2], "crop_image": inv._save_img(crop, f"look_{c['check_id']}.jpg")}
        if any(isinstance(r, Exception) for r in res):
            rec.update(reading="tool_failed", error="; ".join(str(r) for r in res if isinstance(r, Exception)))
        else:
            answers = [read_identity(r.parsed, a) for r, a in zip(res, (ask1, ask2))]
            rec.update(answers=answers, what_i_see=[r.parsed.get("what_i_see", "") for r in res if isinstance(r, Result)],
                       reading=read_look(c, *answers))
        out.append(rec)
    return out


def look_flags(results: list[dict], sheet: dict, path: str, wl: WordLists | None = None) -> list[dict]:
    """The look check's flags, in the Rule Keeper's shape: one per food and detail that differs."""
    from .rules import flag_name

    wl = wl or word_lists()
    rows = {r["ingredient_id"]: r for r in sheet.get("rows", [])}
    out = []
    for c in results:
        if c.get("reading") != "differs":
            continue
        rid, row = c["ingredient_id"], rows.get(c["ingredient_id"], {})
        seen = " / ".join(dict.fromkeys(c["options"][a] for a in c["answers"]))
        detail = {"cut": "cut", "count": "count per plate", "colour": "colour", "cooked": "cooked state", "skin": "skin side"}[c["kind"]]
        out.append({"flag_key": f"looks:{c['kind']}:{rid}", "status": "flag", "kind": "looks_different",
                    "ingredient_id": rid, "ingredient": flag_name(rid, row),
                    "severity": c.get("severity") or SEVERITY[c["kind"]],
                    "severity_reason": f"wrong {detail}: the recipe says {c['expected']}, both close-ups say {seen}",
                    "edit_note": f"Show the {wl.name(rid)} {c['expected']}: the photo shows {seen}.",
                    "watch_ids": [], "item_n": c.get("item_n"), "box": c.get("region"), "evidence_ids": [c["check_id"]],
                    "sentence": f"The {wl.name(rid)}'s {detail}: the recipe says {c['expected']}; asked twice, the close-up said {seen}.",
                    "recipe_line": row.get("name_in_recipe", ""), "path": path})
    return out


def look_notes(results: list[dict]) -> list[str]:
    """The case file's lines for the look check: each question, the recipe's detail and both answers."""
    out = []
    for c in results:
        said = " / ".join(c["options"].get(a, "can't tell") for a in c.get("answers", [])) or c.get("error", "no answer")
        out.append(f"Look check {c['check_id']} ({c['kind']}, {word_lists().name(c['ingredient_id'])}): the recipe says "
                   f"{c['expected']}; the close-ups said {said} → {c.get('reading')}.")
    return out
