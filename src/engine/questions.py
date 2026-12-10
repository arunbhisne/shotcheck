"""The Question Builder and the evidence table. Plain code, used by both paths.

This module is the single owner of:
- which watched items exist and how focus items merge into candidates,
- what a question looks like (options, their order, the region),
- what each verdict needs as evidence (the evidence table),
- how evidence turns into a verdict (used by the fixed path, and to check the Head QA).
"""

from __future__ import annotations

import hashlib
import random
from dataclasses import asdict, dataclass, field
from typing import Any

from .core import ALLOWED_VISIBLE, WordLists, box_area, intersection, is_allowed, seen_foods, sheet_row, valid_box, word_lists

NONE = "none_of_these"
CANT = "cant_tell"
MAX_FOOD_OPTIONS = 5
RESERVED_ALLOWED = 2
CROP_MARGIN = 0.15  # each side
OWN_BOX_SHARE = 0.5  # the region must cover at least half the item's box area

DECOY_POOL = [
    "strawberries", "blueberries", "banana slices", "raspberries", "pineapple chunks",
    "black olives", "boiled egg halves", "prawns", "sweetcorn kernels", "kidney beans",
    "pomegranate seeds", "red cabbage", "orange segments", "grapes",
]


# ---------------------------------------------------------------- watched items


@dataclass
class WatchItem:
    watch_id: str
    kind: str  # "extra" | "missing" | "focus"
    origin: str  # "candidate" | "edit_note" | "sheet_diff" | "other"
    item_n: int | None = None  # extra: the blind-look item
    ingredient_id: str | None = None  # missing / focus: the target ingredient
    maybe: list[str] = field(default_factory=list)  # extra: what the item could be
    merged: list[str] = field(default_factory=list)  # focus ingredients merged into this item
    main: bool = False
    side: str = ""  # focus: "not_allowed" or "must_see"; missing: "must_see"
    reasons: list[str] = field(default_factory=list)
    name: str = ""  # extra: the photo step's own words for the item; else the recipe's name
    region_item: int | None = None  # missing: the photo item the link table says could be it

    @property
    def key(self) -> str:
        """Content key, the same in both paths (seeds and cache don't depend on watch IDs)."""
        if self.kind == "extra":
            return f"extra:item{self.item_n}"
        return f"{self.kind}:{self.ingredient_id}"

    @property
    def target(self) -> str | None:
        """For missing and focus items, the ingredient being looked for."""
        return self.ingredient_id

    @property
    def needs(self) -> dict:
        """The evidence table row for this item."""
        if self.kind == "extra":
            return {"confirmed": "a zoom on the item's own box answering a NOT allowed ingredient",
                    "dropped": "a zoom on the item's own box answering an allowed ingredient"}
        if self.side == "must_see":
            return {"confirmed": "a hunt ending 'not found'",
                    "dropped": "a zoom or hunt showing the ingredient IS there"}
        return {"confirmed": "a zoom or hunt follow-up showing the ingredient IS there",
                "dropped": "a hunt ending 'not found'"}

    def to_dict(self) -> dict:
        d = asdict(self)
        d["key"] = self.key
        d["needs"] = self.needs
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "WatchItem":
        keep = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**keep)


def watch_list_from_candidates(cands: dict) -> list[WatchItem]:
    """Every version 1 candidate (extra and missing) is pre-loaded (the watch list only grows)."""
    out = []
    for c in cands["candidates"]:
        if c["kind"] == "extra":
            why = (f"could be the recipe's {word_lists().name(c['pair'])}; a close-up settles it" if c.get("pair")
                   else "possible extra food: the blind look saw it, and no recipe food explains it")
            out.append(WatchItem(f"W{len(out) + 1}", "extra", "candidate", item_n=c["item_n"], maybe=list(c["maybe"]),
                                 name=c.get("name", ""), reasons=[why]))
        elif c["kind"] == "missing":
            why = (f"possible missing food: the recipe expects it; photo item {c['region_item']} could be it" if c.get("region_item")
                   else "possible missing food: the recipe expects it, and no photo item is linked to it")
            out.append(WatchItem(f"W{len(out) + 1}", "missing", "candidate", ingredient_id=c["ingredient_id"],
                                 main=c.get("main", False), side="must_see", name=c.get("name", ""),
                                 region_item=c.get("region_item"), reasons=[why]))
    return out


def add_focus(watch: list[WatchItem], sheet: dict, iid: str, origin: str, why: str, wl: WordLists | None = None,
              side: str | None = None) -> dict:
    """Add a focus item, or merge it. Never removes anything.

    `side` is given only by a special check: "must_see" or "not_allowed", whatever the
    recipe says. Otherwise the sheet's "visible" decides, and may_see, wont_see and pantry foods
    aren't watched.

    Returns {"result": "added"|"merged"|"not_watched"|"already_watched"|"unknown_ingredient", ...}.
    """
    wl = wl or word_lists()
    if not wl.exists(iid):
        return {"result": "unknown_ingredient", "message": f"{iid!r} is not an ingredient ID; use lookup_ingredient"}
    row = sheet_row(sheet, iid)
    if side is None:
        if row and row["visible"] in ("may_see", "wont_see", "not_delivered"):
            return {"result": "not_watched", "message": f"not watched: {row['visible']}"}
        if not row and wl.is_pantry(iid):
            return {"result": "not_watched", "message": "not watched: not_delivered"}
        if not row and is_allowed(sheet, iid, wl):
            return {"result": "not_watched", "message": f"not watched: the recipe's food is a kind of {wl.name(iid)}"}
        side = "must_see" if (row and row["visible"] == "must_see") else "not_allowed"
    if side == "must_see":
        for w in watch:
            if w.kind in ("missing", "focus") and w.ingredient_id == iid:
                if iid not in w.merged:
                    w.merged.append(iid)
                w.reasons.append(f"also a focus item ({origin}): {why}")
                return {"result": "merged", "watch_id": w.watch_id, "message": f"merged into {w.watch_id}"}
    else:
        # the extra candidate with the lowest item number whose maybe list holds it
        holders = sorted((w for w in watch if w.kind == "extra" and iid in w.maybe), key=lambda w: w.item_n or 0)
        if holders:
            w = holders[0]
            if iid not in w.merged:
                w.merged.append(iid)
            w.reasons.append(f"focus item {iid} ({origin}): {why}")
            return {"result": "merged", "watch_id": w.watch_id, "message": f"merged into {w.watch_id} (item {w.item_n} could be {iid})"}
        for w in watch:
            if w.kind == "focus" and w.ingredient_id == iid and w.side == side:
                w.reasons.append(f"again ({origin}): {why}")
                return {"result": "already_watched", "watch_id": w.watch_id, "message": f"already watched as {w.watch_id}"}
    w = WatchItem(f"W{len(watch) + 1}", "focus", origin, ingredient_id=iid, side=side,
                  main=bool(row and row.get("main")), name=wl.name(iid), reasons=[f"focus item ({origin}): {why}"])
    watch.append(w)
    return {"result": "added", "watch_id": w.watch_id, "message": f"added as {w.watch_id} ({side})"}


SPECIAL_SIDES = {"must_show": "must_see", "must_not_show": "not_allowed"}


def add_special_checks(watch: list[WatchItem], sheet: dict, checks: list[dict] | None, wl: WordLists | None = None) -> list[dict]:
    """A case's special checks become focus items, in code, before either path starts.
    Each is {"food": a name in any language, "check": "must_show" | "must_not_show"}. Returns the
    checks code couldn't understand (an unknown food or check), for a person to read."""
    wl = wl or word_lists()
    unmapped = []
    for c in checks or []:
        ids = wl.lookup(str(c.get("food", "")), limit=1)
        side = SPECIAL_SIDES.get(c.get("check"))
        if not ids or side is None:
            unmapped.append({**c, "why": "no such food in the word list" if not ids else "check must be must_show or must_not_show"})
            continue
        what = "must show" if side == "must_see" else "must not show"
        add_focus(watch, sheet, ids[0], "special_check", f"special check: {c.get('food')} {what}", wl, side=side)
    return unmapped


def sheet_diff(a: dict, b: dict) -> list[dict]:
    """Ingredients whose visible value, form or count differ between two sheets.

    An ingredient in only one sheet shows "absent" for the other.
    """
    wl = word_lists()
    # rows are matched by what a photo can tell apart: a same-look swap isn't a difference
    ra = {wl.visual_id(r["ingredient_id"]): r for r in a.get("rows", [])}
    rb = {wl.visual_id(r["ingredient_id"]): r for r in b.get("rows", [])}
    out = []
    for key in sorted(set(ra) | set(rb), key=lambda i: wl.order(i)):
        x, y = ra.get(key), rb.get(key)
        iid = (x or y)["ingredient_id"]
        if x is None or y is None:
            if _kind_in_other(x or y, b if x else a, wl):
                continue
            out.append({"ingredient_id": iid, "a": {"visible": x["visible"] if x else "absent"},
                        "b": {"visible": y["visible"] if y else "absent"}, "differs": ["visible"]})
            continue
        diffs = [k for k in ("visible", "form", "pieces_total") if x.get(k) != y.get(k)]
        if diffs:
            out.append({"ingredient_id": iid, "a": {k: x.get(k) for k in diffs}, "b": {k: y.get(k) for k in diffs}, "differs": diffs})
    return out


def _kind_in_other(r: dict, other: dict, wl: WordLists) -> bool:
    """A general name in one sheet only ("pasta") is no change when the other sheet shows a kind of it ("pasta
    squares"): one plate map listed the same pasta under both names."""
    iid = r["ingredient_id"]
    return wl.is_general(iid) and any(wl.class_of(o["ingredient_id"]) == iid and o["visible"] in ALLOWED_VISIBLE
                                      for o in other.get("rows", []))


def focus_from_diff(diff: list[dict]) -> list[str]:
    """Every ingredient whose "visible" value differs is a focus item (Head QA prompt; fixed path)."""
    return [d["ingredient_id"] for d in diff if "visible" in d["differs"]]


def focus_from_edit_note_exact(note: str | None, wl: WordLists | None = None) -> list[str]:
    """Fixed path only: edit-note words that match an ingredient name exactly."""
    if not note:
        return []
    wl = wl or word_lists()
    import re

    from .core import _norm

    words = [w for w in re.split(r"[_\-\s]+", note.lower()) if w]
    found: list[str] = []
    # try 3-, 2- and 1-word phrases, longest first
    for size in (3, 2, 1):
        for i in range(len(words) - size + 1):
            phrase = _norm(" ".join(words[i : i + size]))
            ids = wl._names.get(phrase, [])
            if len(ids) == 1 and ids[0] not in found:
                found.append(ids[0])
    return found


# ---------------------------------------------------------------- regions


def resolve_region(region: Any, look: dict) -> tuple[list[float] | None, int | None, str | None]:
    """'item:<n>' or a box. Returns (box, item_n, error). Errors cost no budget."""
    if isinstance(region, str) and region.startswith("item:"):
        try:
            n = int(region.split(":", 1)[1])
        except ValueError:
            return None, None, "region 'item:<n>' needs a number"
        it = next((i for i in look.get("items", []) if i["item_n"] == n), None)
        if it is None:
            return None, None, f"there is no blind-look item {n}"
        return list(it["box"]), n, None
    if isinstance(region, str):
        try:
            import json

            region = json.loads(region)
        except Exception:  # noqa: BLE001
            return None, None, "region must be 'item:<n>' or a box [y_min, x_min, y_max, x_max] on 0-1000"
    probs = valid_box(region)
    if probs:
        return None, None, "; ".join(probs)
    return [float(v) for v in region], None, None


def is_own_box(region_box: list[float], item_n: int | None, region_item: int | None, look: dict) -> bool:
    """'The item's own box': region item:<n>, or a box covering at least half the item's box area."""
    if item_n is None:
        return False
    if region_item is not None:
        return region_item == item_n
    it = next((i for i in look.get("items", []) if i["item_n"] == item_n), None)
    if it is None:
        return False
    a = box_area(it["box"])
    return a > 0 and intersection(region_box, it["box"]) >= OWN_BOX_SHARE * a


def crop_box(box: list[float], margin: float = CROP_MARGIN) -> list[float]:
    """The close-up region: the box plus a margin on each side, clamped to the photo."""
    y0, x0, y1, x1 = box
    h, w = y1 - y0, x1 - x0
    return [max(0.0, y0 - margin * h), max(0.0, x0 - margin * w), min(1000.0, y1 + margin * h), min(1000.0, x1 + margin * w)]


def plate_area(look: dict, margin: float = 0.10, vessel_kinds: tuple[str, ...] | list[str] = ()) -> list[float]:
    """Union of all blind-look food boxes plus 10%; the whole photo if there are none. A vessel of a kind the
    sheet puts the food in, holding no listed item, is searched too: a glass's lemon slices are set aside by
    the photo step, so no item box covers the glass."""
    boxes = [i["box"] for i in look.get("items", []) if not valid_box(i.get("box"))]
    holding = {i.get("vessel") for i in look.get("items", [])}
    boxes += [v["box"] for v in look.get("vessels", []) if v.get("kind") in vessel_kinds and v.get("n") not in holding
              and not valid_box(v.get("box"))]
    if not boxes:
        return [0.0, 0.0, 1000.0, 1000.0]
    y0 = min(b[0] for b in boxes)
    x0 = min(b[1] for b in boxes)
    y1 = max(b[2] for b in boxes)
    x1 = max(b[3] for b in boxes)
    return crop_box([y0, x0, y1, x1], margin)


def hunt_tiles(area: list[float]) -> list[list[float]]:
    """2 x 2 tiles over the plate area, each 60% of its width and height (reading order).

    Neighbours overlap by 20% of the plate area's width (or height). So any item up to
    20% of the plate area's width and 20% of its height lies wholly inside at least one
    tile. Bigger items are cut, but a cut item can usually still be recognised.
    """
    y0, x0, y1, x1 = area
    H, W = y1 - y0, x1 - x0
    ys = [(y0, y0 + 0.6 * H), (y0 + 0.4 * H, y1)]
    xs = [(x0, x0 + 0.6 * W), (x0 + 0.4 * W, x1)]
    return [[ya, xa, yb, xb] for (ya, yb) in ys for (xa, xb) in xs]


# ---------------------------------------------------------------- building the asks


def seed_for(case_id: str, watch_key: str, ask: str) -> int:
    h = hashlib.sha256(f"{case_id}|{watch_key}|{ask}".encode()).hexdigest()
    return int(h[:12], 16)


def shuffled(items: list[str], seed: int) -> list[str]:
    out = list(items)
    random.Random(seed).shuffle(out)
    return out


def extra_options(w: WatchItem, sheet: dict, cands: dict, look: dict, wl: WordLists | None = None) -> tuple[list[str], list[str]]:
    """Foods offered for an extra candidate. Returns (foods, left_out).

    First up to 2 RESERVED recipe foods: the food the link table paired it with ("could be"), always, even when another photo item is linked to it (the same curry in a second pot is still the recipe's chicken); then allowed ingredients no photo item is
    linked to, of its visual family, then lookalikes of what the photo step named; never
    pantry; ID breaks ties. Then the maybe list: merged focus first, then the food the
    photo step named, then the rest in word-list order. At most 5 foods; "none of these" and
    "can't tell" are always added by the asker.
    """
    wl = wl or word_lists()
    links = cands.get("links", [])
    linked = {l["ingredient_id"] for l in links if l["status"] == "linked" and l["ingredient_id"]}
    unlinked_allowed = [r["ingredient_id"] for r in sheet.get("rows", [])
                        if r["visible"] in ALLOWED_VISIBLE and r["ingredient_id"] not in linked
                        and wl.exists(r["ingredient_id"]) and not wl.is_pantry(r["ingredient_id"])]
    item = next((i for i in look.get("items", []) if i["item_n"] == w.item_n), {})
    pair = next((l["ingredient_id"] for l in links if l["item_n"] == w.item_n and l["status"] == "needs_closeup"), None)
    seen = seen_foods(item, wl) if item else []
    same_family = sorted(a for a in unlinked_allowed if wl.class_of(a) == item.get("family"))
    looks: set[str] = set()
    for m in seen + w.maybe:
        looks.update(wl.lookalikes(m))
    lookalike_allowed = sorted(a for a in unlinked_allowed if a in looks and a not in same_family)
    reserved = list(dict.fromkeys(([pair] if pair else []) + same_family + lookalike_allowed))[:RESERVED_ALLOWED]
    named = seen[0] if seen else None
    rest = sorted((m for m in w.maybe if m not in w.merged and m != named), key=wl.order)
    ordered = list(dict.fromkeys(list(w.merged) + ([named] if named else []) + rest))
    ordered = [m for m in ordered if m not in reserved and not (wl.kitchen_made(m) and m not in unlinked_allowed)]
    # never two options a photo can't tell apart: the model could only answer "can't tell"
    kept: list[str] = []
    for m in reserved + ordered:
        if not any(wl.same_look(m, k) for k in kept):
            kept.append(m)
    reserved = [m for m in reserved if m in kept]
    ordered = [m for m in ordered if m in kept]
    room = MAX_FOOD_OPTIONS - len(reserved)
    return reserved + ordered[:room], ordered[room:]


def target_options(w: WatchItem, wl: WordLists | None = None, look: dict | None = None) -> list[str]:
    """Foods for a focus item or missing candidate: the target plus 2 lookalikes, plus up to 2
    foods the photo-only look named on this plate (photo facts, not recipe facts), so a food that
    is there can be named as itself instead of as the nearest option."""
    wl = wl or word_lists()
    t = w.target
    # a same-look partner is the same food in a photo, so it's never offered as a different option
    looks = [l for l in wl.lookalikes(t) if not wl.same_look(l, t)]
    if len(looks) < 2:
        looks += [m for m in wl.members(wl.class_of(t)) if not wl.same_look(m, t) and m not in looks]
    foods = [t] + looks[:2]
    if look:
        seen = [s for i in look.get("items", []) for s in seen_foods(i, wl)]
        near = [s for s in dict.fromkeys(seen) if wl.exists(s) and not wl.is_pantry(s) and not wl.kitchen_made(s)
                and not any(wl.same_look(s, f) for f in foods) and wl.class_of(s) in (wl.class_of(t),) + tuple(wl.class_of(x) for x in wl.lookalikes(t))]
        foods += near[:2]
    return foods


# the trick options' groups where the word list doesn't know the food
DECOY_CLASS = {"strawberries": "fruit", "blueberries": "fruit", "banana slices": "fruit", "raspberries": "fruit", "grapes": "fruit"}


def decoys(case_id: str, w: WatchItem, sheet: dict, look: dict, foods: list[str], n: int = 3, wl: WordLists | None = None) -> list[str]:
    """2 to 3 foods known to be absent, unlike the target. A trick option is never a food of this dish, nor in the
    group of or a look-alike of one: a food on the recipe's plate, one the photo step named, or an option. In one test case
    "red cabbage" was asked on a salad with red onion and purple lettuce, got a right "yes", and the code
    threw away a plate search that had found the sunflower seeds missing."""
    wl = wl or word_lists()
    named = {s for i in look.get("items", []) for s in seen_foods(i, wl)}
    present_ids = {r["ingredient_id"] for r in sheet.get("rows", [])} | named
    near = {r["ingredient_id"] for r in sheet.get("rows", []) if r.get("visible") in ("must_see", "may_see")} | named | set(foods)
    avoid_classes = {wl.class_of(f) for f in near} | {i.get("family") for i in look.get("items", [])}
    like = {x for f in near for x in wl.lookalikes(f)}
    from .core import _norm

    # the photo step's own words too: a food it saw but the word list lacks must never be a decoy
    said = " | ".join(_norm(w) for i in look.get("items", []) for w in [i.get("name", ""), i.get("description", "")] + list(i.get("could_also_be", [])))
    pool = []
    for d in DECOY_POOL:
        ids = wl.lookup(d, limit=1)
        cls = wl.class_of(ids[0]) if ids else DECOY_CLASS.get(d, "unknown")
        if ids and (ids[0] in present_ids or ids[0] in like or near & set(wl.lookalikes(ids[0]))):
            continue
        if cls != "unknown" and cls in avoid_classes:
            continue
        if _norm(d) in said or _norm(d).rstrip("s") in said:
            continue
        pool.append(d)
    return shuffled(pool, seed_for(case_id, w.key, "decoys"))[:n]


def letters(n: int) -> list[str]:
    return [chr(ord("a") + i) for i in range(n)]


def distinct_order(items: list[str], seed: int, avoid: list[list[str]] | None = None) -> list[str]:
    """A seeded order that differs from every order in `avoid` when that is possible.

    A repeat ask must use a new option order, or it would be the same question (and the
    same cached answer) again.
    """
    order = shuffled(items, seed)
    avoid = avoid or []
    for _ in range(len(items)):
        if order not in avoid:
            break
        order = order[1:] + order[:1]
    return order


def _question(w: WatchItem) -> str:
    if w.kind == "extra" and w.name:
        # the Photo Looker's own words (photo only, no recipe), so the asker knows which food is meant
        return f"In the outlined area, a food was described as \"{w.name}\". Which of these is that food?"
    if w.kind == "extra":
        return "Which of these is the food in the close-up?"
    return "Which of these do you see in the close-up?"


def _identity_text(w: WatchItem, opts: dict, shown, note: str = "") -> str:
    said = {NONE: "none of these", CANT: "can't tell"}
    lines = [f"({k}) {said[v] if v in said else shown(v)}" for k, v in opts.items()]
    return "Question: " + _question(w) + ("\n" + note if note else "") + "\nOptions:\n" + "\n".join(lines)


def identity_ask(case_id: str, w: WatchItem, foods: list[str], ask_label: str, wl: WordLists | None = None,
                 avoid: list[list[str]] | None = None) -> dict:
    """One identity question: the foods in a seeded order, then "none of these" and "can't tell"."""
    wl = wl or word_lists()
    food_order = distinct_order(foods, seed_for(case_id, w.key, ask_label), avoid)
    opts = dict(zip(letters(len(food_order) + 2), food_order + [NONE, CANT]))
    # names only: with the looks shown here, unclear specks got a confident wrong name in a test run;
    # the looks stay in the plate search, where they help say "no" to a look-alike
    return {"label": ask_label, "type": "identity", "options": opts, "text": _identity_text(w, opts, wl.name), "order": food_order}


# Where a must-see food should be, as the plate search asks it: a food sprinkled on top must show on top;
# specks mixed into a dip don't prove it.
# the recipe's description says where a food sits, but placement is styling unless a step states it: the
# BBQ sauce described "drizzled on top" got "no" when it was pooled under the chicken
ANY_PLACE = "Judge only what each food is, by its colour, texture and shape. It may sit anywhere: on top, underneath, beside or mixed in."
PLACE_TEXT = {"on_top": "Look only at food sprinkled or placed on top of the dish. Ignore anything mixed into a sauce, dip or dollop."}


def on_plate(row: dict | None) -> bool:
    """Does a person see this row's food as itself? component_ids are where it is seen: its own components, or the
    ones a part of it still shows in. An ingredient that only goes into something else (none) isn't; an older
    sheet's row has no component_ids and counts."""
    return bool(row) and row.get("visible") in ("must_see", "may_see") and row.get("component_ids", [None]) != []


def described(iid: str, row: dict | None, wl: WordLists | None = None) -> str:
    """A food as a question shows it: when the sheet has the food on the plate, its own look from the food list
    first, then the sheet's finished look ("basil (large smooth bright green oval leaves; in this dish: wilted into
    the hot soup)"); else only the food list's raw look. The finished look alone can drop what
    tells a food from a look-alike, its colour: "roasted half-moons with light browned patches" half-matched carrot
    half-moons in a hunt for zucchini."""
    wl = wl or word_lists()
    if not (on_plate(row) and row.get("looks_like")):
        return wl.shown(iid)
    own = wl.looks(iid)
    return f"{wl.name(iid)} ({own + '; in this dish: ' if own else ''}{row['looks_like']})"


def presence_ask(case_id: str, w: WatchItem, foods: list[str], ask_label: str, wl: WordLists | None = None,
                 avoid: list[list[str]] | None = None, place: str | None = None, row: dict | None = None) -> dict:
    """`row` is the sheet's row for the target: the target is described as the sheet describes it."""
    wl = wl or word_lists()
    order = distinct_order(foods, seed_for(case_id, w.key, ask_label), avoid)
    opts = dict(zip(letters(len(order)), order))
    shown = {k: described(v, row, wl) if v == w.target else wl.shown(v) for k, v in opts.items()}
    text = (PLACE_TEXT[place] + "\n" if place in PLACE_TEXT else "") + "\n".join(f"({k}) {t}" for k, t in shown.items())
    return {"label": ask_label, "type": "presence", "options": opts, "text": text, "order": order}


# ---------------------------------------------------------------- recipe first and the mirror rule


def _pair(w: WatchItem, cands: dict) -> str | None:
    """The recipe food the link table paired an extra item with ("could be")."""
    return next((l["ingredient_id"] for l in cands.get("links", [])
                 if l["item_n"] == w.item_n and l["status"] == "needs_closeup" and l["ingredient_id"]), None)


def _like(food: str, row: dict, wl: WordLists) -> bool:
    rid = row["ingredient_id"]
    return wl.same_look(food, rid) or food in wl.lookalikes(rid) or rid in wl.lookalikes(food) or food in row.get("confusable_with", [])


def recipe_first_row(w: WatchItem, foods: list[str], sheet: dict, cands: dict, wl: WordLists | None = None) -> dict | None:
    """Recipe first: the recipe row an extra item must be checked against before a close-up answer naming a
    food the recipe doesn't allow is believed. First the food the Linker paired the item with, then a row the
    answer looks like (the food list's look-alikes, a same-look group, the row's confusable_with). A raw
    ingredient that only goes into something else is checked as what it goes into (sriracha in a BBQ sauce).
    None when the recipe has nothing the item could be."""
    wl = wl or word_lists()
    pair = _pair(w, cands)
    picks = ([sheet_row(sheet, pair)] if pair else []) + [r for r in sheet.get("rows", []) if any(_like(f, r, wl) for f in foods)]
    for r in picks:
        if on_plate(r) and r.get("looks_like"):
            return r
        for x in [sheet_row(sheet, i) for i in (r or {}).get("goes_into", [])]:
            if not (on_plate(x) and x.get("looks_like")):
                continue
            if r.get("visible") == "may_see":
                # still seen as itself inside the mixture (chopped parsley in a herb and almond topping): ask about
                # the food, described in its mixture. Asking about the whole topping got "yes" for cress lying on it
                # (in a planted test case); a food blended away (sriracha in a BBQ sauce) is checked as the mixture
                return dict(r, looks_like=f"{x.get('kind') or wl.name(x['ingredient_id'])}: {x['looks_like']}",
                            component_ids=x.get("component_ids"))
            return x
    return None


def recipe_first_asks(case_id: str, w: WatchItem, row: dict, food: str, wl: WordLists | None = None) -> list[dict]:
    """Two identity questions on the item's own box, the order swapped between them: the recipe's food as the sheet
    describes it in this dish, or `food` (the close-up's answer) as the food list describes it. A fair comparison:
    a yes/no question about the recipe's food alone, among easy decoys, got "yes" for cress lying on a herb topping
    that holds the recipe's parsley, although both close-ups had picked cress over parsley (in a planted test case)."""
    wl = wl or word_lists()
    t = row["ingredient_id"]
    shown = {t: described(t, row, wl), food: wl.shown(food)}
    first = shuffled([t, food], seed_for(case_id, w.key, "recipe_first"))
    asks = []
    for n, order in enumerate((first, first[::-1]), 1):
        opts = dict(zip(letters(4), order + [NONE, CANT]))
        asks.append({"label": f"recipe_first{n}", "type": "identity", "options": opts, "order": order, "target": t, "food": food,
                     "text": _identity_text(w, opts, shown.get, ANY_PLACE)})
    return asks


def read_recipe_first(a1: str, a2: str, ask: dict) -> dict:
    """Both asks pick the recipe's food: it is that food (dropped). Both pick the close-up's answer: the extra
    stands, named by it. Anything else: unsure."""
    if a1 == a2 == ask["target"]:
        return {"reading": "recipe_first_recipe", "result": "problem_absent", "food": ask["target"]}
    if a1 == a2 == ask["food"]:
        return {"reading": "recipe_first_extra", "result": "problem_present", "food": ask["food"]}
    return {"reading": "recipe_first_unclear", "result": "unsure", "food": None}


def mirror_reading(w: WatchItem, answers: list[str], sheet: dict, cands: dict, wl: WordLists | None = None) -> dict | None:
    """The mirror rule: close-up answers that name only foods the recipe doesn't allow, none of them a
    recipe food or like one, on an item the Linker paired with nothing, confirm the extra even when they
    can't agree which food it is (parsley, then "can't tell" twice, on a dish with no herb). Named by the
    most common answer. None when the rule doesn't apply; "none of these" never counts as agreement."""
    wl = wl or word_lists()
    foods = [a for a in answers if a not in (NONE, CANT)]
    if not foods or NONE in answers or _pair(w, cands) or any(is_allowed(sheet, f, wl) for f in foods):
        return None
    if recipe_first_row(w, foods, sheet, cands, wl) is not None:
        return None
    food = max(dict.fromkeys(foods), key=foods.count)
    said = ", ".join(wl.name(a) if a not in (NONE, CANT) else "can't tell" for a in answers)
    return {"reading": "mirror", "result": "problem_present", "food": food,
            "note": f"exact food uncertain (the close-ups said {said}); the recipe has nothing like it"}


# ---------------------------------------------------------------- reading the answers


def read_identity(answer: dict, ask: dict) -> str:
    """A letter answer to a food ID, NONE or CANT. Unknown letters count as CANT."""
    return ask["options"].get(str(answer.get("choice", "")).strip().lower().strip("()"), CANT)


def read_hunt(votes: list[list[str]], clean: bool) -> str:
    """A plate search's reading from each tile's answers, in the order asked. A tile shows the food when it said
    "yes" twice. Not found allows one stray "yes" among all the tiles' answers, every other answer "no": in two test cases
    7 "no" of 8 ended "please check", and both foods really were missing. Asking the stray tile again only
    repeated the mistake (glazed salmon taken for the recipe's glazed chicken, twice). A trick option that got
    "yes" leaves the search unsure."""
    if not clean:
        return "unsure"
    if any(v.count("yes") >= 2 for v in votes):
        return "is_there"
    answers = [a for v in votes for a in v]
    if answers and answers.count("yes") <= 1 and answers.count("yes") + answers.count("no") == len(answers):
        return "not_found"
    return "unsure"


def decoys_clean(answers: dict) -> bool:
    return not any(str(v).lower() == "yes" for v in answers.values())


def read_zoom(w: WatchItem, a1: str, a2: str, clean: bool, sheet: dict) -> dict:
    """The reading of a close-up's two answers: a1, a2 are food IDs, NONE or CANT. Returns {"reading", "result", "food"}.

    result is one of problem_present, problem_absent, no_conclusion, unsure, unsure_waiting.
    """
    is_food = lambda a: a not in (NONE, CANT)
    if not clean:
        return {"reading": "decoy_yes", "result": "unsure", "food": None}
    if w.kind == "extra":
        if is_food(a1) and is_food(a2):
            if not word_lists().same_look(a1, a2):  # two foods a photo can't tell apart agree
                return {"reading": "contradict", "result": "unsure", "food": None}
            return _definite(w, a1, sheet)
        if a1 == NONE and a2 == NONE:
            return {"reading": "none_twice", "result": "unsure", "food": None}
        if (is_food(a1) and a2 == CANT) or (is_food(a2) and a1 == CANT):
            return {"reading": "waiting", "result": "unsure_waiting", "food": a1 if is_food(a1) else a2}
        if is_food(a1) or is_food(a2):  # a food and "none of these"
            return {"reading": "contradict", "result": "unsure", "food": None}
        return {"reading": "no_answer", "result": "unsure", "food": None}
    t = w.target
    said_t = [names_target(a, w, sheet) for a in (a1, a2)]
    if all(said_t):
        return _definite(w, t, sheet)
    if any(said_t):
        other = a2 if said_t[0] else a1
        if other == CANT:
            return {"reading": "waiting", "result": "unsure_waiting", "food": t}
        return {"reading": "contradict", "result": "unsure", "food": None}
    # neither ask named the target: this close-up isn't it
    if a1 == CANT and a2 == CANT:
        return {"reading": "no_answer", "result": "unsure", "food": None}
    return {"reading": "not_here", "result": "no_conclusion", "food": None}


def _definite(w: WatchItem, food: str, sheet: dict) -> dict:
    if w.kind == "extra":
        res = "problem_absent" if is_allowed(sheet, food) else "problem_present"
        return {"reading": "definite", "result": res, "food": food}
    if not names_target(food, w, sheet):
        return {"reading": "not_here", "result": "no_conclusion", "food": food}
    return {"reading": "is_there", "result": map_is_there(w), "food": food}


SAUCY = ("sauce", "dairy_sauce")


def mixture_parts(sheet: dict, target: str | None, wl: WordLists | None = None) -> list[str]:
    """A sauce stirred into another loses its own form and becomes that mixture, so seeing a part
    is seeing the mixture. The parts of a sauce on the plate: sauces the plate map sends into it that aren't seen on
    their own (mayonnaise in a sweet chili dip)."""
    wl = wl or word_lists()
    if not target or wl.class_of(target) not in SAUCY:
        return []
    return [r["ingredient_id"] for r in sheet.get("rows", []) if target in (r.get("goes_into") or [])
            and r.get("visible") == "wont_see" and wl.class_of(r["ingredient_id"]) in SAUCY]


def names_target(food: str, w: WatchItem, sheet: dict, wl: WordLists | None = None) -> bool:
    """Does a close-up answer name the watched food: the food, a same-look partner or a part of its mixture?"""
    wl = wl or word_lists()
    return wl.same_look(food, w.target) or food in mixture_parts(sheet, w.target, wl)


def map_is_there(w: WatchItem) -> str:
    return "problem_absent" if w.side == "must_see" else "problem_present"


def map_not_found(w: WatchItem) -> str:
    return "problem_present" if w.side == "must_see" else "problem_absent"


def settle_waiting(w: WatchItem, waiting_food: str, second: str, sheet: dict) -> dict:
    """Second opinion on 'unsure, waiting': only the SAME definite answer settles it."""
    if second == waiting_food or (w.kind != "extra" and names_target(second, w, sheet) and names_target(waiting_food, w, sheet)):
        return _definite(w, waiting_food, sheet)
    return {"reading": "second_disagrees", "result": "unsure", "food": None}


# ---------------------------------------------------------------- evidence and verdicts


VERDICTS = ("confirmed", "dropped", "unsure", "couldnt_check")


def qualifies(w: WatchItem, ev: dict, direction: str) -> bool:
    """Does this evidence record meet the evidence table for `direction` (confirmed/dropped)?"""
    want = "problem_present" if direction == "confirmed" else "problem_absent"
    if ev.get("result") != want or ev.get("replaced_by"):
        return False
    if w.kind == "extra":
        return ev["type"] in ("zoom", "second_opinion_zoom") and bool(ev.get("own_box"))
    # missing / focus
    reading = ev.get("reading")
    if direction == "confirmed":
        return (reading == "not_found") if w.side == "must_see" else (reading == "is_there")
    return (reading == "is_there") if w.side == "must_see" else (reading == "not_found")


def live_records(evidence: list[dict], w: WatchItem) -> list[dict]:
    return [e for e in evidence if e.get("watch_key") == w.key and not e.get("replaced_by")]


def conflicting(w: WatchItem, evidence: list[dict]) -> bool:
    """Any live record pointing each way (for an extra: only records from its own box count)."""
    recs = live_records(evidence, w)
    if w.kind == "extra":
        recs = [e for e in recs if e.get("own_box")]
    results = {e.get("result") for e in recs}
    return "problem_present" in results and "problem_absent" in results


def verdict_from_evidence(w: WatchItem, evidence: list[dict]) -> tuple[str, list[str]]:
    """The fixed path's verdict, from the same evidence table the Head QA is checked against."""
    recs = live_records(evidence, w)
    if recs and all(e.get("result") == "couldnt_check" for e in recs):
        return "couldnt_check", [e["evidence_id"] for e in recs]
    if conflicting(w, evidence):
        return "unsure", [e["evidence_id"] for e in recs]
    for direction in ("confirmed", "dropped"):
        q = [e["evidence_id"] for e in recs if qualifies(w, e, direction)]
        if q:
            return direction, q
    if any(e.get("result") == "couldnt_check" for e in recs):
        return "couldnt_check", [e["evidence_id"] for e in recs]
    return "unsure", [e["evidence_id"] for e in recs]


def check_verdicts(watch: list[WatchItem], evidence: list[dict], verdicts: list[dict]) -> list[str]:
    """The verdict check inside submit_verdicts. Returns problems; [] = accepted."""
    probs: list[str] = []
    by_id = {w.watch_id: w for w in watch}
    ev_by_id = {e["evidence_id"]: e for e in evidence}
    given: dict[str, dict] = {}
    for v in verdicts if isinstance(verdicts, list) else []:
        wid = v.get("watch_id")
        if wid not in by_id:
            probs.append(f"{wid}: not on the watch list")
            continue
        if wid in given:
            probs.append(f"{wid}: more than one verdict")
            continue
        given[wid] = v
    if not isinstance(verdicts, list):
        probs.append("verdicts must be a list")
    for w in watch:
        v = given.get(w.watch_id)
        if v is None:
            probs.append(f"{w.watch_id}: no verdict (every watched item needs one)")
            continue
        val = v.get("verdict")
        if val not in VERDICTS:
            probs.append(f"{w.watch_id}: verdict must be one of {', '.join(VERDICTS)}")
            continue
        if not str(v.get("sentence", "")).strip():
            probs.append(f"{w.watch_id}: add one plain sentence a person can read")
        cited = v.get("evidence_ids") or []
        for eid in cited:
            e = ev_by_id.get(eid)
            if e is None:
                probs.append(f"{w.watch_id}: evidence {eid} doesn't exist")
            elif e.get("watch_key") != w.key:
                probs.append(f"{w.watch_id}: evidence {eid} belongs to another watched item")
        if val in ("unsure", "couldnt_check"):
            continue
        if conflicting(w, evidence):
            probs.append(f"{w.watch_id}: the evidence points both ways; the only accepted verdict is 'unsure'")
            continue
        ok = [eid for eid in cited if eid in ev_by_id and ev_by_id[eid].get("watch_key") == w.key and qualifies(w, ev_by_id[eid], val)]
        if not ok:
            probs.append(f"{w.watch_id}: '{val}' needs {w.needs[val]}; none of the cited evidence shows that")
    return probs
