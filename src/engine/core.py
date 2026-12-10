"""The standard steps (Steps 1 to 4). Always run, in this order, for every photo.

- Photo Prep (Step 2, code): neutral name, rotation fixed, metadata stripped, paperwork kept.
- Recipe Reader (Step 1, AI text): the ingredient journey sheet, then code checks.
- Photo Looker (Step 3, AI vision): the blind look. Sees the photo only (the recipe wall).
- Linking (Step 4): the text Matcher (AI, text only) links photo items to recipe foods, code
  guard rules check every link, and the link table gives the candidates. Only "extra" and
  "missing" enter the watch list.
"""

from __future__ import annotations

import io
import json
import re
import unicodedata
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image as PILImage
from PIL import ImageOps

from .config import DATA_DIR
from .trace import on_saved
from .llm import LLM, CouldntCheck, Image, Request, load_prompt

ALLOWED_VISIBLE = ("must_see", "may_see", "wont_see", "not_delivered")
NOT_ALLOWED_VISIBLE = ("must_not_see",)

# ---------------------------------------------------------------- word lists


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


class WordLists:
    """The shared word lists: one ID per ingredient, visual classes, detail words."""

    def __init__(self, data: dict):
        self.data = data
        self.version = data["version"]
        self.ingredients: dict[str, dict] = data["ingredients"]
        self.classes: dict[str, str] = data["classes"]
        self.details: dict[str, list[str]] = data["details"]
        self.ambiguous: dict[str, dict] = data.get("ambiguous_names", {})
        # the recipe sheet's details: meaning, examples, not-for, reader, allowed words
        self.field_guide: dict[str, dict] = data.get("field_guide", {})
        # foods a photo can't tell apart count as one
        self._visual: dict[str, str] = {m: g for g, ms in data.get("same_look_groups", {}).items() for m in ms}
        self._order = {iid: i for i, iid in enumerate(self.ingredients)}
        self._names: dict[str, list[str]] = {}
        for iid, ing in self.ingredients.items():
            keys = {_norm(iid.replace("_", " "))}
            for lang in ("en", "de", "nl"):
                for n in ing.get(lang, []):
                    keys.add(_norm(re.sub(r"\(.*?\)", "", n)))
            for k in keys:
                if k:
                    self._names.setdefault(k, [])
                    if iid not in self._names[k]:
                        self._names[k].append(iid)

    @classmethod
    def load(cls, path: Path | None = None) -> "WordLists":
        return cls(json.loads((path or DATA_DIR / "word_lists.json").read_text(encoding="utf-8")))

    def visual_id(self, iid: str | None) -> str | None:
        """The ID a photo can tell apart: a same-look group's name, or the ingredient itself."""
        return self._visual.get(iid, iid) if iid else iid

    def same_look(self, a: str | None, b: str | None) -> bool:
        return a is not None and b is not None and self.visual_id(a) == self.visual_id(b)

    def exists(self, iid: str) -> bool:
        return iid in self.ingredients

    def class_of(self, iid: str) -> str:
        return self.ingredients.get(iid, {}).get("class", "unknown")

    def is_general(self, iid: str) -> bool:
        """A general name whose kinds are the rest of its class: "pasta" for pasta squares, "onion" for red onion."""
        return self.class_of(iid) == iid

    def role(self, iid: str) -> str:
        return self.ingredients.get(iid, {}).get("role", "unknown")

    def allergen(self, iid: str) -> str | None:
        return self.ingredients.get(iid, {}).get("allergen")

    def is_pantry(self, iid: str) -> bool:
        return self.role(iid) == "pantry"

    def kitchen_made(self, iid: str) -> bool:
        """A dish part a recipe usually makes from its own foods (a dressing): offered in a close-up only
        when the recipe delivers it ready-made."""
        return bool(self.ingredients.get(iid, {}).get("kitchen_made"))

    def name(self, iid: str) -> str:
        ing = self.ingredients.get(iid)
        if ing:
            return ing["en"][0]
        return iid.split(":", 1)[1] if iid.startswith("UNKNOWN:") else iid.replace("_", " ")

    def looks(self, iid: str) -> str | None:
        """The food's own short look, where the word list has one ("thin green hollow tubes...")."""
        return self.ingredients.get(iid, {}).get("looks")

    def shown(self, iid: str) -> str:
        """The name as a close-up question shows it: with a short look where the word list has one,
        so similar foods can be told apart ("chives (thin green hollow tubes...)")."""
        looks = self.looks(iid)
        return f"{self.name(iid)} ({looks})" if looks else self.name(iid)

    def order(self, iid: str) -> int:
        return self._order.get(iid, 10_000)

    def members(self, cls: str) -> list[str]:
        return [iid for iid, ing in self.ingredients.items() if ing["class"] == cls]

    def lookalikes(self, iid: str) -> list[str]:
        return list(self.ingredients.get(iid, {}).get("lookalikes", []))

    def lookup(self, name: str, limit: int = 3) -> list[str]:
        """A name in any language (or an edit-note fragment) to up to `limit` IDs."""
        key = _norm(name)
        if not key:
            return []
        if key in self._names:
            return self._names[key][:limit]
        if key.replace(" ", "_") in self.ingredients:
            return [key.replace(" ", "_")]
        # singular/plural and partial words, ranked by word-list order
        found: list[str] = []
        for k, ids in self._names.items():
            if key == k.rstrip("s") or k == key.rstrip("s") or (len(key) >= 4 and (key in k.split() or k in key.split())):
                for i in ids:
                    if i not in found:
                        found.append(i)
        found.sort(key=self.order)
        return found[:limit]

    def names_in(self, text: str) -> list[str]:
        """IDs whose names appear in the text as whole words, the longest name first, so
        "sour cream dip" gives sour_cream and never cream. Plurals count ("carrots")."""
        words = _norm(re.sub(r"\(.*?\)", "", text)).split()
        found: list[str] = []
        used: set[int] = set()
        for size in range(min(4, len(words)), 0, -1):
            for i in range(len(words) - size + 1):
                span = set(range(i, i + size))
                if used & span:
                    continue
                key = " ".join(words[i:i + size])
                ids = self._names.get(key) or self._names.get(key[:-1] if key.endswith("s") else "") or []
                if ids:
                    used |= span
                    found += [x for x in ids if x not in found]
        return found

    def family_block(self) -> str:
        """The visual families, the only list the Photo Looker gets (no ingredient IDs)."""
        return "FAMILY LIST (visual families)\n" + "\n".join(f"{c}: {d}" for c, d in self.classes.items())

    def field_guide_block(self) -> str:
        """The field guide as text, level by level in answer order: the one place each detail is defined."""
        out = []
        for level, fields in self.field_guide.items():
            out.append(f"== {level.upper()} ==")
            for name, g in fields.items():
                lines = [f"{name}: {g['meaning']}."]
                if g.get("words"):
                    lines.append(f"  Words: {', '.join(g['words'])}")
                for r in g.get("rules", []):
                    lines.append(f"  - {r}")
                lines.append(f"  Examples: {'; '.join(g['examples'])}")
                lines.append(f"  Not for: {g['dont_use_for']}")
                lines.append(f"  Read by: {'; '.join(g['read_by'])}")
                out.append("\n".join(lines))
        return "\n\n".join(out)

    def recipe_block(self) -> str:
        """What the Recipe Reader (v3) gets besides the recipe: IDs, country names, the field guide."""
        ing_lines = [f"{iid}: {', '.join(ing['en'][:3])}" for iid, ing in self.ingredients.items()]
        return (
            "FOOD LIST (id: names)\n" + "\n".join(ing_lines)
            + "\n\nAMBIGUOUS NAMES BY COUNTRY\n" + json.dumps(self.ambiguous, ensure_ascii=False)
            + "\n\nFIELD GUIDE (fill the fields in this order)\n" + self.field_guide_block()
        )


@lru_cache(maxsize=1)
def word_lists() -> WordLists:
    return WordLists.load()


# ---------------------------------------------------------------- boxes


def valid_box(box: Any) -> list[str]:
    """Problems with a box in Gemini's [y_min, x_min, y_max, x_max] 0-1000 format."""
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return ["a box needs 4 numbers: [y_min, x_min, y_max, x_max]"]
    if not all(isinstance(v, (int, float)) for v in box):
        return ["box values must be numbers"]
    y0, x0, y1, x1 = box
    probs = []
    if min(box) < 0 or max(box) > 1000:
        probs.append("box values must be between 0 and 1000")
    if y1 <= y0 or x1 <= x0:
        probs.append("box must have y_min < y_max and x_min < x_max")
    return probs


def box_to_pixels(box: list[float], width: int, height: int) -> tuple[int, int, int, int]:
    """[y_min, x_min, y_max, x_max] on 0-1000 to pixel (left, top, right, bottom), clamped."""
    y0, x0, y1, x1 = box
    left = max(0, min(width, round(x0 / 1000 * width)))
    right = max(0, min(width, round(x1 / 1000 * width)))
    top = max(0, min(height, round(y0 / 1000 * height)))
    bottom = max(0, min(height, round(y1 / 1000 * height)))
    return left, top, right, bottom


def box_area(box: list[float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def intersection(a: list[float], b: list[float]) -> float:
    y0, x0 = max(a[0], b[0]), max(a[1], b[1])
    y1, x1 = min(a[2], b[2]), min(a[3], b[3])
    return max(0.0, y1 - y0) * max(0.0, x1 - x0)


# ---------------------------------------------------------------- Step 2: Photo Prep


@dataclass
class PreparedPhoto:
    photo_id: str
    path: Path
    width: int
    height: int
    paperwork: dict


def parse_paperwork(original_name: str, pattern: str | None) -> dict:
    """Read the original file name into paperwork with a pattern kept outside the repo.

    The pattern is a regular expression with named groups (year, week, country,
    recipe, version, note ...). Without a pattern, only the raw name is kept.
    Real names come in several styles, so the pattern may hold one expression per
    line: the first that matches wins. One name can't appear twice in an expression,
    so a group name with a trailing digit (note1, note2) fills its base name (note).
    """
    out: dict[str, Any] = {"original_name": original_name}
    if not pattern:
        return out
    stem = Path(original_name).stem
    for line in (ln.strip() for ln in pattern.splitlines()):
        m = re.search(line, stem) if line else None
        if not m:
            continue
        for k, v in m.groupdict().items():
            if v is not None:
                out.setdefault(k.rstrip("0123456789") or k, v)
        if "note" in out:
            out["edit_note"] = out.pop("note")
        break
    return out


def prepare_photo(src: Path, out_dir: Path, photo_id: str, pattern: str | None = None) -> PreparedPhoto:
    """Save a neutral copy: rotation fixed, metadata stripped, neutral name (Step 2).

    Re-encoding drops EXIF/XMP data, which can carry file names or edit history,
    so nothing about the original name can reach a vision model.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    with PILImage.open(src) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        dest = out_dir / f"{photo_id}.jpg"
        im.save(dest, format="JPEG", quality=95, optimize=True)
        w, h = im.size
    return PreparedPhoto(photo_id, dest, w, h, parse_paperwork(src.name, pattern))


# ---------------------------------------------------------------- Step 1: Recipe Reader (the plate map)

# The plate map's levels in answer order; each ingredient holds its parts. The field guide defines every field.
MAP_LEVELS = ("vessels", "components", "ingredients")
FIELD_TYPES = {"pieces_total": {"type": "integer"}, "main": {"type": "boolean"}, "shows": {"type": "boolean"},
               "confusable_with": {"type": "array", "items": {"type": "string"}}}  # every other field is text
VISIBLE_RANK = {"must_see": 3, "may_see": 2, "wont_see": 1, "not_delivered": 0}
GONE = "gone"


def map_schema() -> dict:
    """The answer form, built from the field guide in its order: each component's journey and
    looks_like come before visible and main (Gemini writes the fields in this order). A one-line
    meaning sits next to each field."""
    guide = word_lists().field_guide

    def level(name: str) -> dict:
        props = {}
        for field, g in guide[name].items():
            spec = {"type": "array", "items": level("parts")} if field == "parts" else dict(FIELD_TYPES.get(field, {"type": "string"}))
            spec["description"] = g["meaning"].split(". ")[0][:150]
            if g.get("words"):
                spec["enum"] = list(g["words"])
            props[field] = spec
        return {"type": "object", "properties": props, "required": list(props)}

    return {"type": "object",
            "properties": {"servings": {"type": "integer"}, **{lv: {"type": "array", "items": level(lv)} for lv in MAP_LEVELS}},
            "required": ["servings", *MAP_LEVELS]}


def recipe_text(recipe: dict) -> str:
    """A recipe dict as plain text for the Recipe Reader."""
    lines = [
        f"Recipe: {recipe.get('title', '')}",
        f"Country: {recipe.get('country', '')}",
        f"Servings: {recipe.get('servings', '')}",
        "",
        "Ingredients (delivered in the box):",
    ]
    for ing in recipe.get("ingredients", []):
        amt = " ".join(str(x) for x in (ing.get("amount", ""), ing.get("unit", "")) if x)
        opt = " (optional)" if ing.get("optional") else ""
        lines.append(f"- {amt + ' ' if amt else ''}{ing['name']}{opt}")
    pantry = recipe.get("pantry", [])
    if pantry:
        lines += ["", "From your pantry (not delivered):"] + [f"- {p}" for p in pantry]
    lines += ["", "Steps:"]
    for i, step in enumerate(recipe.get("steps", []), 1):
        lines.append(f"{i}. {step}")
    if recipe.get("allergens"):
        lines += ["", "Allergens: " + ", ".join(recipe["allergens"])]
    return "\n".join(lines)


def _flat(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def recipe_lines(recipe: dict) -> list[dict]:
    """Every ingredient and pantry line. The recipe is the one owner of which lines are pantry or optional."""
    box = [{"name": i["name"], "amount": " ".join(str(x) for x in (i.get("amount", ""), i.get("unit", "")) if x),
            "pantry": False, "optional": bool(i.get("optional"))} for i in recipe.get("ingredients", [])]
    return box + [{"name": p, "amount": "", "pantry": True, "optional": False} for p in recipe.get("pantry", [])]


def match_lines(entries: list[dict], recipe: dict) -> tuple[list[int | None], list[str]]:
    """Each ingredient entry's recipe line, by normalised name_in_recipe (an amount in front or
    "(optional)" behind is forgiven), and E1's problems: a line with no entry, an entry for no line,
    or two entries for one line."""
    lines = recipe_lines(recipe)
    forms = [{_norm(l["name"]), _norm(f"{l['amount']} {l['name']}")} for l in lines]
    used = [False] * len(lines)
    which: list[int | None] = []
    probs: list[str] = []
    for e in entries:
        name = str(e.get("name_in_recipe", ""))
        key = re.sub(r" optional$", "", _norm(name))
        hits = [i for i, f in enumerate(forms) if key in f]
        free = next((i for i in hits if not used[i]), None)
        if free is None:
            probs.append(f"'{name}' has more than one ingredient entry: write exactly one entry per line" if hits else
                         f"'{name}' is not an ingredient or pantry line: copy name_in_recipe exactly from one line, without the amount")
        else:
            used[free] = True
        which.append(free)
    probs += [f"the {'pantry' if l['pantry'] else 'ingredient'} line '{l['name']}' has no ingredient entry: add exactly one"
              for l, u in zip(lines, used) if not u]
    return which, probs


def map_errors(m: Any, recipe: dict) -> list[str]:
    """Map errors E1 to E4, marked below. Each sends the Recipe Reader one retry with this text; two failures
    make the case "couldn't check", never a pass."""
    if not isinstance(m, dict) or not all(isinstance(m.get(k), list) for k in MAP_LEVELS) or not m["components"]:
        return ["the answer needs 'vessels', 'components' (not empty) and 'ingredients' lists"]
    probs: list[str] = []
    vessel_ids = [v.get("id") for v in m["vessels"]]
    comp_ids = [c.get("id") for c in m["components"]]
    for what, ids in (("vessel", vessel_ids), ("component", comp_ids)):
        dup = sorted({str(i) for i in ids if ids.count(i) > 1})
        if dup:
            probs.append(f"{what} ids must be unique; repeated: {', '.join(dup)}")
    probs += match_lines(m["ingredients"], recipe)[1]  # E1
    fed: set[str] = set()
    for e in m["ingredients"]:
        name = e.get("name_in_recipe")
        if not e.get("parts"):
            probs.append(f"'{name}' has no parts: say where it goes (a component id, or gone)")
        for p in e.get("parts") or []:
            to = p.get("goes_to")
            if to != GONE and to not in comp_ids:  # E2
                probs.append(f"'{name}' part '{p.get('part')}' goes to '{to}', which is neither a component id nor gone")
            fed.add(to)
    visible = word_lists().field_guide["components"]["visible"]["words"]
    for c in m["components"]:
        cid = c.get("id")
        if cid not in fed:  # E3: a component no ingredient feeds is invented
            probs.append(f"component {cid} ('{c.get('name')}') has no ingredient part going to it: add the parts it is made from, or leave it out")
        if c.get("vessel") not in vessel_ids:  # E4
            probs.append(f"component {cid} sits in vessel '{c.get('vessel')}', which is not a vessel id")
        if c.get("visible") not in visible:
            probs.append(f"component {cid}: visible must be one of {', '.join(visible)}")
    return probs


def _feeding(m: dict, cid: str) -> list[dict]:
    """A component's ingredients: the entries with a part going to it (worked out, never written twice)."""
    return [e for e in m["ingredients"] if any(p.get("goes_to") == cid for p in e.get("parts", []))]


def check_map(m: dict, recipe: dict, wl: WordLists) -> list[str]:
    """Content fixes after the Recipe Reader (F1, F2, F3, F5, F6, marked below), on a map that passed
    map_errors. Code applies each and notes it, so a person can see what code changed."""
    notes: list[str] = []
    text = _flat(recipe_text(recipe))
    lines = recipe_lines(recipe)
    for n, (e, i) in enumerate(zip(m["ingredients"], match_lines(m["ingredients"], recipe)[0]), 1):
        e.update(key=f"I{n}", pantry=bool(i is not None and lines[i]["pantry"]), optional=bool(i is not None and lines[i]["optional"]))
        iid = e.get("ingredient_id", "")
        if not iid.startswith("UNKNOWN:") and not wl.exists(iid):  # F5
            notes.append(f"{iid}: not in the food list, marked UNKNOWN")
            e["ingredient_id"] = f"UNKNOWN:{e.get('name_in_recipe') or iid}"
    kinds = {v["id"]: v.get("kind") for v in m["vessels"]}
    for c in m["components"]:
        cid, fid = c["id"], c.get("food_id", "")
        if not fid.startswith("UNKNOWN:") and not wl.exists(fid):  # F5
            notes.append(f"{cid}: {fid} is not in the food list, marked UNKNOWN")
            c["food_id"] = f"UNKNOWN:{c.get('name') or fid}"
        odd = [x for x in c.get("confusable_with", []) if not wl.exists(x)]
        if odd:
            notes.append(f"{cid}: look-alikes not in the food list left out: {', '.join(odd)}")
            c["confusable_with"] = [x for x in c["confusable_with"] if wl.exists(x)]
        if c.get("source") == "stated":  # F1
            q = _flat(c.get("quote", ""))
            if not q or q not in text:
                notes.append(f"{cid}: quote not found word for word in the recipe; source stated -> inferred")
                c["source"] = "inferred"
        glass = kinds.get(c.get("vessel")) == "glass"  # F6: the vessel says whether it is in a glass
        if glass and c.get("where") == "in_side_bowl":
            notes.append(f"{cid}: sits in a glass, so where in_side_bowl -> in_glass")
            c["where"] = "in_glass"
        elif not glass and c.get("where") == "in_glass":
            notes.append(f"{cid}: where in_glass but its vessel isn't a glass -> other")
            c["where"] = "other"
        feeding = _feeding(m, cid)
        groups = {e.get("alternative_group") or "" for e in feeding}
        if all(e["pantry"] for e in feeding):  # F2: allowed, never looked for
            if c["visible"] != "not_delivered":
                notes.append(f"{cid}: made only from pantry lines; visible {c['visible']} -> not_delivered")
                c["visible"] = "not_delivered"
        elif c["visible"] == "must_see" and (all(e["optional"] for e in feeding) or (len(groups) == 1 and "" not in groups)):  # F3
            why = "optional lines" if all(e["optional"] for e in feeding) else f"either-or group {groups.pop()}"
            notes.append(f"{cid}: made only from {why}; must_see -> may_see")
            c["visible"] = "may_see"
        if c.get("main") and c["visible"] != "must_see":
            # the field guide says a main food is always must_see; code can't tell which answer is wrong, so a person reads it
            notes.append(f"{cid}: marked main but visible is {c['visible']}; check by hand")
    return notes


_NOT_STATED = {k: "not_stated" for k in ("form", "cooked", "where", "arrangement")}
_QUOTED = re.compile(r"[„“”\"«»][^„“”\"«»]*[„“”\"«»]")


def _food_ids(comps) -> list[str]:
    return list(dict.fromkeys(c["food_id"] for c in comps))


def rows_from_map(m: dict, wl: WordLists) -> tuple[list[dict], list[str]]:
    """The rows every later step reads: still one row per food ID, so flag keys,
    candidates and scoring don't change. Returns the rows and F4's notes."""
    kinds = {v["id"]: v.get("kind", "other") for v in m["vessels"]}
    rows: dict[str, dict] = {}
    for fid in dict.fromkeys(c["food_id"] for c in m["components"]):
        comps = [c for c in m["components"] if c["food_id"] == fid]
        top = max(comps, key=lambda c: VISIBLE_RANK.get(c["visible"], 0))  # the first of the most visible
        rows[fid] = {
            "name_in_recipe": " + ".join(dict.fromkeys(e["name_in_recipe"] for c in comps for e in _feeding(m, c["id"]))),
            "ingredient_id": fid, "kind": ", ".join(dict.fromkeys(c["name"] for c in comps)),
            **{k: top.get(k) for k in ("form", "cooked", "arrangement", "pieces_total", "source", "quote")},
            "where": top["where"] if len({c["where"] for c in comps}) == 1 else "other",
            "looks_like": "; and ".join(c["looks_like"] for c in comps),
            "visible": top["visible"], "main": any(c.get("main") for c in comps),
            "vessels": list(dict.fromkeys(kinds.get(c["vessel"], "other") for c in comps)),
            "confusable_with": list(dict.fromkeys(x for c in comps for x in c.get("confusable_with", []))),
            "component_ids": [c["id"] for c in comps], "goes_into": []}
    # an ingredient that isn't a component's food stays allowed on the plate (never "extra"). It is looked for only
    # where a part of it still shows as itself (sesame seeds in a dip), with that component's visible and place:
    # missing seeds went unchecked when every such part was wont_see
    left: dict[str, list[dict]] = {}
    for e in m["ingredients"]:
        if e["ingredient_id"] not in rows:
            left.setdefault(e["ingredient_id"], []).append(e)
    for iid, es in left.items():
        parts = [p for e in es for p in e["parts"]]
        into = [c for c in m["components"] if any(p.get("goes_to") == c["id"] for p in parts)]
        delivered = not all(e["pantry"] for e in es)
        shown = [c for c in into if delivered and any(p.get("goes_to") == c["id"] and p.get("shows") for p in parts)]
        rows[iid] = {"name_in_recipe": " + ".join(dict.fromkeys(e["name_in_recipe"] for e in es)), "ingredient_id": iid,
                     "kind": es[0]["name_in_recipe"], **_NOT_STATED, "pieces_total": 0,
                     "looks_like": f"goes into {', '.join(dict.fromkeys(c['name'] for c in into))}" if into else GONE,
                     "visible": "wont_see" if delivered else "not_delivered", "main": False,
                     "source": "stated", "quote": es[0]["name_in_recipe"], "vessels": [], "confusable_with": [], "component_ids": [],
                     "goes_into": _food_ids(into)}
        if shown:
            rows[iid].update(
                visible=max(shown, key=lambda c: VISIBLE_RANK.get(c["visible"], 0))["visible"],
                where=shown[0]["where"] if len({c["where"] for c in shown}) == 1 else "other",
                vessels=list(dict.fromkeys(kinds.get(c["vessel"], "other") for c in shown)),
                looks_like="; and ".join(f"{wl.name(iid)}, seen in {c['name']}: {c['looks_like']}" for c in shown),
                component_ids=[c["id"] for c in shown])
    # F4: a food named inside a line ("mayonnaise with black sesame") is allowed, never "extra". A product name in
    # quotes is left out: a spice mix named after paprika doesn't put a bell pepper on the plate
    notes: list[str] = []
    for e in m["ingredients"]:
        for iid in wl.names_in(_QUOTED.sub(" ", e["name_in_recipe"])):
            if iid in rows:
                continue
            vis = "not_delivered" if e["pantry"] else "may_see"
            rows[iid] = {"name_in_recipe": e["name_in_recipe"], "ingredient_id": iid, "kind": wl.name(iid), **_NOT_STATED,
                         "pieces_total": 0, "looks_like": f"named in the line '{e['name_in_recipe']}'", "visible": vis, "main": False,
                         "source": "stated", "quote": e["name_in_recipe"], "vessels": [], "confusable_with": [], "component_ids": [],
                         "goes_into": _food_ids(c for c in m["components"] if any(p.get("goes_to") == c["id"] for p in e["parts"]))}
            notes.append(f"{iid}: named in the line '{e['name_in_recipe']}' but had no row; added as {vis} by code")
    return list(rows.values()), notes


def sheet_from_map(raw: dict, recipe: dict, wl: WordLists | None = None) -> dict:
    """The saved sheet: the per-food rows next to the plate map they come from."""
    wl = wl or word_lists()
    m = json.loads(json.dumps(raw))
    notes = check_map(m, recipe, wl)
    rows, more = rows_from_map(m, wl)
    return {"servings": m.get("servings"), "rows": rows, "plate_map": m, "check_notes": notes + more,
            "unknown_ids": [r["ingredient_id"] for r in rows if r["ingredient_id"].startswith("UNKNOWN:")]}


RECIPE_PROMPT_VERSION = "v4"
# the Reader's thinking level is a setting (THINKING_RECIPE), like its model, so a model switch can change both


def recipe_request(llm: LLM, recipe: dict, raw_dir: Path | None = None, model: str | None = None,
                   thinking: str | None = None) -> Request:
    """Step 1's AI call for one recipe version. Cached by its input, so a recipe is read once."""
    return Request(
        purpose="journey_sheet",
        model=model or llm.settings.model_recipe,
        prompt_name="recipe-reader",
        prompt_version=RECIPE_PROMPT_VERSION,
        system=load_prompt("recipe-reader", RECIPE_PROMPT_VERSION),
        parts=[word_lists().recipe_block(), "RECIPE\n" + recipe_text(recipe)],
        schema=map_schema(),
        thinking=thinking or llm.settings.thinking_recipe,
        validate=lambda m: map_errors(m, recipe),
        retry_with_errors=True,
        raw_dir=raw_dir,
    )


def sheet_from_result(res, recipe: dict) -> dict:
    """Code checks after the Recipe Reader, plus where the sheet came from."""
    sheet = sheet_from_map(res.parsed, recipe)
    sheet["version_id"] = recipe.get("version_id")
    sheet["meta"] = {"model": res.model, "prompt": res.prompt, "word_lists": word_lists().version,
                     "cost_usd": res.cost_usd, "seconds": res.seconds, "cache_hit": res.cache_hit, "call_id": res.call_id}
    return sheet


def read_recipe(llm: LLM, recipe: dict, raw_dir: Path | None = None, model: str | None = None, thinking: str | None = None) -> dict:
    """Step 1. One AI call per recipe version (cached by input), then code checks."""
    return sheet_from_result(llm.generate(recipe_request(llm, recipe, raw_dir, model, thinking)), recipe)


# ---------------------------------------------------------------- Step 3: Photo Looker

PHOTO_PROMPT_VERSION = "v3"


def look_schema() -> dict:
    """Photo Looker v2: describe first, name last; no ingredient IDs; vessels with boxes."""
    wl = word_lists()
    box = {"type": "array", "items": {"type": "integer"}, "description": "[y_min, x_min, y_max, x_max], 0-1000"}
    vessel = {"type": "object", "properties": {
        "n": {"type": "integer", "description": "the vessel's number: 1, 2, ..."},
        "kind": {"type": "string", "enum": wl.details["vessel"]},
        "box": box}, "required": ["n", "kind", "box"]}
    item = {"type": "object", "properties": {
        "box": box,
        "vessel": {"type": "integer", "description": "the number of the vessel it is in or on; 0 if none"},
        "where": {"type": "string", "enum": wl.details["where"]},
        "description": {"type": "string", "description": "what you see, in this order: colour, shape or cut, count, cooked look, coating"},
        "family": {"type": "string", "enum": list(wl.classes)},
        "unclear_because": {"type": "string", "enum": wl.details["unclear_because"]},
        "name": {"type": "string", "description": "a plain food name, written last"},
        "could_also_be": {"type": "array", "items": {"type": "string"}, "description": "up to 2 other plain food names it could be"},
    }, "required": ["box", "vessel", "where", "description", "family", "unclear_because", "name", "could_also_be"]}
    return {"type": "object", "properties": {
        "vessels": {"type": "array", "items": vessel},
        "packaging_visible": {"type": "boolean"},
        "props": {"type": "array", "items": {"type": "string"}},
        "items": {"type": "array", "items": item}},
        "required": ["vessels", "packaging_visible", "props", "items"]}


def look_problems(look: Any) -> list[str]:
    if not isinstance(look, dict) or not isinstance(look.get("items"), list) or not isinstance(look.get("vessels"), list):
        return ["the answer needs 'vessels' and 'items' lists"]
    probs = []
    for i, it in enumerate(look["items"], 1):
        bp = valid_box(it.get("box"))
        if bp:
            probs.append(f"item {i}: {bp[0]}")
    for v in look["vessels"]:
        bp = valid_box(v.get("box"))
        if bp:
            probs.append(f"vessel {v.get('n')}: {bp[0]}")
    return probs


def parse_look(raw: dict, wl: WordLists | None = None) -> dict:
    """The boundary: the Photo Looker's answer becomes the engine's look, checked once.

    Vessels and items are numbered 1, 2, ... in the order given. An item's vessel number that
    doesn't exist becomes none; a word outside its list becomes "cant_tell", "clear" or
    "unknown"; at most 2 "could also be" names. Code works out "in a side bowl" from the vessel,
    so that answer has one source. Items in a glass are set aside: drinks aren't part
    of the dish (there are no drink recipes yet).
    """
    wl = wl or word_lists()
    vessels: list[dict] = []
    renum: dict[Any, int] = {}
    for v in raw.get("vessels", []):
        if valid_box(v.get("box")) or v.get("kind") not in wl.details["vessel"]:
            continue
        renum.setdefault(v.get("n"), len(vessels) + 1)
        vessels.append({"n": len(vessels) + 1, "kind": v["kind"], "box": list(v["box"])})
    kinds = {v["n"]: v["kind"] for v in vessels}
    items: list[dict] = []
    in_glass: list[dict] = []
    for it in raw.get("items", []):
        vessel = renum.get(it.get("vessel"))
        rec = {"description": str(it.get("description", "")).strip(), "name": str(it.get("name", "")).strip(),
               "could_also_be": [str(x).strip() for x in it.get("could_also_be", []) if str(x).strip()][:2],
               "family": it.get("family") if it.get("family") in wl.classes else "unknown",
               "vessel": vessel, "side_bowl": kinds.get(vessel) == "side_bowl",
               "where": it.get("where") if it.get("where") in wl.details["where"] else "cant_tell",
               "unclear_because": it.get("unclear_because") if it.get("unclear_because") in wl.details["unclear_because"] else "clear",
               "box": list(it["box"])}
        if kinds.get(vessel) == "glass":
            in_glass.append(rec)
        else:
            items.append({"item_n": len(items) + 1, **rec})
    return {"vessels": vessels, "packaging_visible": bool(raw.get("packaging_visible")),
            "props": [str(p) for p in raw.get("props", [])], "items": items, "set_aside_in_glass": in_glass}


def blind_look(llm: LLM, photo_path: Path, raw_dir: Path | None = None) -> dict:
    """Step 3. The photo only: no recipe, no dish name, no file name, no ingredient list (the recipe wall)."""
    wl = word_lists()
    img = Image(photo_path.read_bytes(), "image/jpeg", "high", "full photo")
    res = llm.generate(
        Request(
            purpose="blind_look",
            model=llm.settings.model_vision,
            prompt_name="photo-looker",
            prompt_version=PHOTO_PROMPT_VERSION,
            system=load_prompt("photo-looker", PHOTO_PROMPT_VERSION),
            parts=[wl.family_block(), img, "List every food item in this photo."],
            schema=look_schema(),
            thinking="low",
            validate=look_problems,
            raw_dir=raw_dir,
        )
    )
    look = parse_look(res.parsed, wl)
    look["meta"] = {"model": res.model, "prompt": res.prompt, "word_lists": wl.version,
                    "cost_usd": res.cost_usd, "seconds": res.seconds, "cache_hit": res.cache_hit, "call_id": res.call_id}
    return look


def wall_leaks(prompt: str, recipes: list[dict], wl: WordLists | None = None) -> list[str]:
    """Names of the recipes' foods (in any of the word list's languages) that a photo prompt
    mentions. The recipe wall needs none: one innocent example could hint at the answer."""
    wl = wl or word_lists()
    text = f" {_norm(prompt)} "
    ids: list[str] = []
    for r in recipes:
        for ing in r.get("ingredients", []) + [{"name": p} for p in r.get("pantry", [])]:
            ids += [x for x in wl.names_in(ing["name"]) if x not in ids]
    hits = []
    for iid in ids:
        ing = wl.ingredients[iid]
        names = {_norm(iid.replace("_", " "))} | {_norm(re.sub(r"\(.*?\)", "", n)) for lang in ("en", "de", "nl") for n in ing.get(lang, [])}
        hits += [n for n in sorted(names) if n and f" {n} " in text and n not in hits]
    return hits


def seen_foods(item: dict, wl: WordLists | None = None) -> list[str]:
    """Foods the photo step itself named for an item (its name and "could also be" names).
    These are photo facts: no recipe went into them."""
    wl = wl or word_lists()
    out: list[str] = []
    for words in [item.get("name", "")] + list(item.get("could_also_be", [])):
        out += [x for x in wl.names_in(words) if x not in out]
    return out


# ---------------------------------------------------------------- Step 4: linking photo items to recipe foods


def is_allowed(sheet: dict, iid: str, wl: WordLists | None = None) -> bool:
    """Seeing it is fine for must_see, may_see, wont_see, not_delivered.

    No row, or must_not_see, is not allowed. Pantry items from the word list are
    allowed even without a row (an oil drizzle is never an error).
    """
    wl = wl or word_lists()
    rows = [r for r in sheet.get("rows", []) if wl.same_look(r["ingredient_id"], iid)]
    if rows:  # a same-look partner in the recipe counts as this food
        return any(r["visible"] in ALLOWED_VISIBLE for r in rows)
    if wl.is_general(iid) and any(wl.class_of(r["ingredient_id"]) == iid and r["visible"] in ALLOWED_VISIBLE for r in sheet.get("rows", [])):
        return True  # "pasta" seen, the recipe's pasta squares on the plate: they are pasta
    return wl.is_pantry(iid)


def seen_inside(row: dict | None) -> bool:
    """A food a person sees as itself inside another part of the dish (sesame seeds in a dip): the plate map sends it
    into that part, and the part shows."""
    return bool(row and row.get("component_ids") and row.get("goes_into"))


def sheet_row(sheet: dict, iid: str) -> dict | None:
    exact = next((r for r in sheet.get("rows", []) if r["ingredient_id"] == iid), None)
    if exact is not None:
        return exact
    wl = word_lists()  # else a same-look partner's row
    return next((r for r in sheet.get("rows", []) if wl.same_look(r["ingredient_id"], iid)), None)


LINK_PROMPT_VERSION = "v1"
LINK_KINDS = ("same_food", "looks_same", "could_be", "none")
LINK_SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {"item_n": {"type": "integer"}, "reason": {"type": "string"},
                       "link": {"type": "string", "enum": list(LINK_KINDS)}, "ingredient_id": {"type": "string"}},
        "required": ["item_n", "reason", "link", "ingredient_id"]}}},
    "required": ["items"],
}


@dataclass
class Link:
    """One row of the link table: a photo item, a recipe food, or both.

    status: linked (the item is that food; nothing to check), needs_closeup (it could be;
    both the item and the food stay watched), unlinked (an item no recipe food explains, or a
    must-see food no item shows), needs_person (looks the same as the recipe food, but the two differ in an allergen: a photo can't settle it).
    """

    item_n: int | None
    ingredient_id: str | None
    how: str  # same_food | looks_same | could_be | none | pantry | fallback
    status: str  # linked | needs_closeup | unlinked | needs_person
    reason: str = ""
    note: str = ""
    seen_as: str = ""  # cut_small only: the look-alike the photo step named, when it isn't the recipe's food

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Link":
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})


def recipe_foods(sheet: dict, wl: WordLists | None = None) -> list[dict]:
    """Recipe rows a photo item could be: everything delivered, never pantry. An unknown ID counts only when it is
    a dish the plate map puts on the plate (pancakes, a salsa, a lemonade): the food list can't name every dish a
    recipe makes, and a dish the Linker can't see would be hunted as missing or flagged as extra. An unknown
    line seen inside a dish (a parsley-or-chives line in a topping) stays out: a link to it would stand on the
    Matcher's word alone, and a herb line is where swaps happen."""
    wl = wl or word_lists()
    return [r for r in sheet.get("rows", []) if r["visible"] != "not_delivered" and not wl.is_pantry(r["ingredient_id"])
            and (wl.exists(r["ingredient_id"]) or (r["ingredient_id"].startswith("UNKNOWN:") and r.get("component_ids")
                                                   and not seen_inside(r)))]


def link_request(llm: LLM, sheet: dict, look: dict, raw_dir: Path | None = None) -> Request:
    """The text Matcher: recipe foods and the photo step's words, never the photo."""
    foods = "\n".join(f"{r['ingredient_id']} | {r['name_in_recipe']} | {r['kind']} | {r['visible']} | main {r['main']} | {r.get('looks_like', '')}"
                      for r in recipe_foods(sheet))
    kinds = {v["n"]: v["kind"] for v in look.get("vessels", [])}
    items = "\n".join(
        f"{it['item_n']} | {it['description']}; named {it['name']}" + (f"; could also be {', '.join(it['could_also_be'])}" if it["could_also_be"] else "")
        + f" | {it['family']} | {it['where']}" + (f", in the {kinds[it['vessel']].replace('_', ' ')}" if it.get("vessel") in kinds else "")
        for it in look.get("items", []))
    return Request("link_items", llm.settings.model_vision, "link-text", LINK_PROMPT_VERSION, load_prompt("link-text", LINK_PROMPT_VERSION),
                   ["LIST 1, RECIPE FOODS (id | name | kind | visible | main | looks_like)\n" + foods,
                    "LIST 2, PHOTO ITEMS (number | the specialist's words | family | where)\n" + items],
                   LINK_SCHEMA, "low", raw_dir=raw_dir)


def _looks_same_note(item_food: str, recipe_food: str, wl: WordLists) -> tuple[str, str]:
    """A look-alike passes with a note, unless the two foods differ in an allergen."""
    a, b = wl.allergen(item_food), wl.allergen(recipe_food)
    note = f"looks the same as {wl.name(recipe_food)}: a photo can't show the difference"
    if a != b:
        return "needs_person", note + f", and they differ in allergens ({a or 'none'} against {b or 'none'}); can't check from the photo"
    return "linked", note


def guard(answer: dict, sheet: dict, look: dict, wl: WordLists | None = None) -> dict[int, Link]:
    """Code checks every link the Matcher gives. A link stands only when the photo
    step's own words support it; anything unproven becomes a close-up for both sides."""
    wl = wl or word_lists()
    foods = {r["ingredient_id"] for r in recipe_foods(sheet, wl)}
    items = {it["item_n"]: it for it in look.get("items", [])}
    out: dict[int, Link] = {}
    for a in answer.get("items", []) if isinstance(answer, dict) else []:
        n, iid, how, reason = a.get("item_n"), (a.get("ingredient_id") or None), a.get("link"), str(a.get("reason", ""))
        if n not in items or n in out:
            continue  # an item number that doesn't exist, or a second answer for one item
        seen = seen_foods(items[n], wl)
        if how not in ("same_food", "looks_same", "could_be") or iid not in foods:
            pantry = next((s for s in seen if wl.is_pantry(s)), None)  # an oil drizzle is never an error
            out[n] = Link(n, pantry, "pantry", "linked", reason) if pantry else Link(n, None, "none", "unlinked", reason)
            continue  # rule 4: an ID that isn't the recipe's is dropped
        family = items[n]["family"]
        rivals = [f for f in foods if f != iid and wl.class_of(f) == family]
        partner = next((s for s in seen if s != iid and wl.same_look(s, iid)), None)
        # rule 1. A made dish with no food-list ID can't be named by the photo step, so the Matcher's words are the only evidence
        if how == "same_food" and (iid in seen or iid.startswith("UNKNOWN:") or (wl.class_of(iid) == family and not rivals)):
            if partner and iid not in seen:  # the photo named a look-alike: say so
                status, note = _looks_same_note(partner, iid, wl)
                out[n] = Link(n, iid, "looks_same", status, reason, note)
            else:
                out[n] = Link(n, iid, "same_food", "linked", reason)
        elif how == "looks_same" and partner:  # rule 2: only a group the word list holds
            status, note = _looks_same_note(partner, iid, wl)
            out[n] = Link(n, iid, "looks_same", status, reason, note)
        else:  # rule 3: one close-up settles it
            out[n] = Link(n, iid, "could_be", "needs_closeup", reason)
    return out


# The more a food is cut, the more it loses the shape and texture that tell it from a look-alike.
# The plate map's cut words that leave small pieces, a mash or a spread (from the recipe's own steps)
SMALL_CUTS = {"diced", "minced", "pieces", "chunks", "strips", "slices", "round_slices", "half_moons", "rings", "grated",
              "shredded", "crumbled", "torn", "ribbons", "pureed", "mashed"}
# herbs and leaves: recipes often leave the cut unsaid, so the photo step's words count too
LEAFY = {"leafy_herb", "green_strands", "salad_leaf"}
SMALL_WORDS = re.compile(r"\b(chopped|minced|diced|specks?|bits|pieces|shredded|torn|wilted)\b")


def cut_small(row: dict, item: dict, wl: WordLists) -> str | None:
    """How the recipe's food lost its shape, or None: cut small by the recipe's steps, or, for a herb or a leaf, seen
    chopped or wilted in the photo."""
    if row.get("form") in SMALL_CUTS:
        return row["form"].replace("_", " ")
    if wl.class_of(row["ingredient_id"]) in LEAFY and SMALL_WORDS.search((item.get("description") or "").lower()):
        return "chopped or wilted in the photo"
    return None


def cut_small_links(links: list[Link], sheet: dict, look: dict, wl: WordLists | None = None) -> list[Link]:
    """The rule for look-alikes cut small. A photo item the photo step names as a recipe food's look-alike (the food
    list's look-alikes), by its own name, IS that recipe food when the recipe cuts it small and no other item on the plate is it:
    parsley and coriander, leek and spring onion, cucumber and courgette, diced potato and pineapple can't be told
    apart. A food that keeps its shape (whole seeds, wedges) still gets its close-up; so does a main protein, whose
    swap matters most, and a look-alike with another allergen. The Linker's own "could be" isn't enough: it
    pairs cress with chives, and in one test case that pairing was a real swap. The price: a real swap of chopped look-alikes
    passes, with a note in the case file."""
    wl = wl or word_lists()
    rows = {r["ingredient_id"]: r for r in recipe_foods(sheet, wl) if r["visible"] in ("must_see", "may_see")}
    items = {it["item_n"]: it for it in look.get("items", [])}
    shown = {l.ingredient_id for l in links if l.status in ("linked", "needs_person") and l.ingredient_id}
    for l in links:
        if l.item_n is None or l.status not in ("needs_closeup", "unlinked"):
            continue
        # the photo step's own name, not its "could also be": when it says the item could be the recipe's chives,
        # the close-up decides (tiny flecks named parsley, could also be dill or chives)
        it = items[l.item_n]
        seen = wl.names_in(it.get("name", ""))
        for rid in ([l.ingredient_id] if l.status == "needs_closeup" else list(rows)):
            r = rows.get(rid)
            if r is None or wl.role(rid) == "protein" or any(wl.same_look(rid, x) for x in shown):
                continue
            said = next((s for s in seen if s == rid or wl.same_look(s, rid) or s in wl.lookalikes(rid) or rid in wl.lookalikes(s)), None)
            how = cut_small(r, it, wl) if said else None
            if not how or wl.allergen(said) != wl.allergen(rid):
                continue
            l.status, l.how, l.ingredient_id = "linked", "cut_small", rid  # every spot of chopped parsley is the parsley
            l.seen_as = "" if said == rid else said
            l.note = (f"is named {wl.name(said)} by the photo step; the recipe's {wl.name(rid)} is cut small ({how}) and no other "
                      f"item on the plate is it, so it counts as the {wl.name(rid)}: a photo can't tell the two apart"
                      if said != rid else f"is the recipe's {wl.name(rid)}, cut small ({how})")
            break
    return links


def link_items(llm: LLM, sheet: dict, look: dict, raw_dir: Path | None = None) -> tuple[list[Link], dict]:
    """Step 4. The link table: one row per photo item, then one per must-see food no item shows.

    If the Matcher fails twice, every item and every must-see food is checked (fallback C):
    more checks, never fewer."""
    try:
        res = llm.generate(link_request(llm, sheet, look, raw_dir))
    except CouldntCheck as e:
        by_item, meta = {}, {"fallback": f"the Matcher failed, so everything is checked: {e}"}
        how = "fallback"
    else:
        by_item = guard(res.parsed, sheet, look)
        meta = {"model": res.model, "prompt": res.prompt, "cost_usd": res.cost_usd, "seconds": res.seconds,
                "cache_hit": res.cache_hit, "call_id": res.call_id}
        how = "none"
    links = [by_item.get(it["item_n"]) or Link(it["item_n"], None, how, "unlinked",
                                               "the Matcher failed" if how == "fallback" else "the Matcher left this item out")
             for it in look.get("items", [])]
    links = cut_small_links(links, sheet, look)
    shown = {l.ingredient_id for l in links if l.status in ("linked", "needs_person")}
    for r in sheet.get("rows", []):
        if r["visible"] == "must_see" and r["ingredient_id"] not in shown:
            links.append(Link(None, r["ingredient_id"], how, "unlinked", "no photo item is linked to this food"))
    return links, meta


def extra_maybe(item: dict, sheet: dict, wl: WordLists | None = None) -> list[str]:
    """What an unexplained item could be: foods the photo step named, then its family's
    members, leaving out what the recipe allows."""
    wl = wl or word_lists()
    out = [s for s in seen_foods(item, wl) if not is_allowed(sheet, s, wl)]
    if item.get("family", "unknown") != "unknown":
        out += [m for m in wl.members(item["family"]) if m not in out and not is_allowed(sheet, m, wl)]
    return out


def candidates_from_links(sheet: dict, look: dict, links: list[Link], wl: WordLists | None = None) -> dict:
    """The watch list's starting point. Only "extra" and "missing" become candidates."""
    wl = wl or word_lists()
    rows = {r["ingredient_id"]: r for r in sheet.get("rows", [])}
    items = {it["item_n"]: it for it in look.get("items", [])}
    cands: list[dict] = []
    for l in links:
        if l.item_n is not None:
            visible = rows.get(l.ingredient_id, {}).get("visible")
            if l.status == "needs_person" or (l.status == "linked" and (l.how == "pantry" or visible in ALLOWED_VISIBLE)):
                continue
            it = items[l.item_n]
            maybe = ([l.ingredient_id] if l.status == "linked" else []) + extra_maybe(it, sheet, wl)  # linked to a must_not_see food
            cands.append({"kind": "extra", "item_n": l.item_n, "name": it["description"] or it["name"], "family": it["family"],
                          "maybe": list(dict.fromkeys(maybe)), "pair": l.ingredient_id if l.status == "needs_closeup" else None,
                          "box": it["box"]})
        elif rows.get(l.ingredient_id, {}).get("visible") == "must_see":
            r = rows[l.ingredient_id]
            pair = next((p.item_n for p in links if p.status == "needs_closeup" and p.ingredient_id == l.ingredient_id), None)
            cands.append({"kind": "missing", "ingredient_id": l.ingredient_id, "main": bool(r.get("main")),
                          "name": r.get("name_in_recipe", l.ingredient_id), "family": wl.class_of(l.ingredient_id), "region_item": pair})
    for i, c in enumerate(cands, 1):
        c["cand_id"] = f"C{i}"
    return {"candidates": cands, "links": [l.to_dict() for l in links]}


# ---------------------------------------------------------------- the test set and the case folders


class TestSet:
    """The private test set: cases.json, recipes/<version>.json and photos/<photo_id>.jpg.

    Lives in SHOTCHECK_PRIVATE_DIR/test-set, never in the repo.
    """

    __test__ = False  # not a pytest test class

    def __init__(self, root: Path):
        self.root = root

    @property
    def cases_file(self) -> Path:
        return self.root / "cases.json"

    def cases(self) -> list[dict]:
        return json.loads(self.cases_file.read_text(encoding="utf-8"))["cases"]

    def case(self, case_id: str) -> dict:
        c = next((c for c in self.cases() if c["case_id"] == case_id), None)
        if c is None:
            raise KeyError(f"no case {case_id}")
        return c

    def recipe(self, version_id: str) -> dict:
        r = json.loads((self.root / "recipes" / f"{version_id}.json").read_text(encoding="utf-8"))
        r.setdefault("version_id", version_id)
        return r

    def photo_path(self, photo_id: str) -> Path:
        return self.root / "photos" / f"{photo_id}.jpg"

    def paperwork(self, photo_id: str) -> dict:
        p = self.root / "photos" / f"{photo_id}.paperwork.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


class CaseStore:
    """private/runs/<run_id>/<case_id>/: every file a case writes."""

    def __init__(self, runs_dir: Path, run_id: str):
        self.run_id = run_id
        self.run_dir = runs_dir / run_id

    def case_dir(self, case_id: str) -> Path:
        d = self.run_dir / case_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def save(self, case_id: str, name: str, data: Any) -> Path:
        p = self.case_dir(case_id) / name
        if isinstance(data, str):
            p.write_text(data, encoding="utf-8")
        else:
            p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        on_saved(p.parent, name, data)  # the case's timeline
        return p

    def load(self, case_id: str, name: str, default: Any = None) -> Any:
        p = self.run_dir / case_id / name
        if not p.exists():
            return default
        return json.loads(p.read_text(encoding="utf-8")) if name.endswith(".json") else p.read_text(encoding="utf-8")

    def exists(self, case_id: str, name: str) -> bool:
        return (self.run_dir / case_id / name).exists()
