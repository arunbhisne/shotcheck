"""Zoom check, hunt and second opinion (Steps 5 and 6).

The AI members here (Zoom Inspector, Second Opinion) see a close-up and one neutral
question. They never see the recipe or the expected answer (the recipe wall).
Both paths use this module, with the same questions and the same answer cache.
"""

from __future__ import annotations

import io
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image as PILImage
from PIL import ImageDraw

from .core import box_to_pixels, seen_inside, sheet_row
from .llm import LLM, Image, Request, Result, load_prompt
from .questions import (
    CANT,
    NONE,
    WatchItem,
    crop_box,
    decoys,
    decoys_clean,
    extra_options,
    hunt_tiles,
    identity_ask,
    is_own_box,
    map_is_there,
    map_not_found,
    mirror_reading,
    mixture_parts,
    plate_area,
    presence_ask,
    read_hunt,
    read_identity,
    read_recipe_first,
    read_zoom,
    recipe_first_asks,
    recipe_first_row,
    resolve_region,
    settle_waiting,
    target_options,
)
from .trace import on_check

PROMPT_VERSION = "v1"
MIN_CROP_SIDE = 384  # a very small close-up is enlarged to this short side
FULL_PHOTO_LONG_SIDE = 1536  # the outlined full photo is sent smaller than the original


ASK_SCHEMA = {
    "type": "object",
    "properties": {"choice": {"type": "string"}, "what_i_see": {"type": "string"}},
    "required": ["choice", "what_i_see"],
}


def _presence_schema(keys: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {
            "answers": {
                "type": "object",
                "properties": {k: {"type": "string", "enum": ["yes", "no", "cant_tell"]} for k in keys},
                "required": keys,
            }
        },
        "required": ["answers"],
    }


@dataclass
class CaseContext:
    case_id: str
    photo_path: Path
    sheet: dict  # the target version's journey sheet
    look: dict
    cands: dict
    case_dir: Path


SECONDS_PER_ROUND = 40  # one round of a plate search (up to 5 questions at once) with nothing cached; test runs saw 20 to 50 s


def _other(result: str) -> str:
    return "problem_absent" if result == "problem_present" else "problem_present"


def _late(deadline: float | None, need: float = SECONDS_PER_ROUND) -> bool:
    """True when a new round couldn't finish before Head QA's deadline. No deadline (the rules path): never."""
    return deadline is not None and time.time() + need > deadline


def _votes(rec: dict) -> list[list[str]]:
    """A plate search's answers per tile; a record saved by an older version has no "votes" and is rebuilt from its passes."""
    if rec.get("votes"):
        return rec["votes"]
    out = [[a] for a in rec.get("pass1") or []]
    if rec.get("followup_tile"):
        out[rec["followup_tile"] - 1].append(rec.get("followup"))
    for i, a in enumerate(rec.get("pass2") or []):
        out[i].append(a)
    return out


@dataclass
class Investigation:
    """One path's investigation of one case: its evidence, calls, cost and time."""

    llm: LLM
    ctx: CaseContext
    path: str  # "head_qa" or "fixed"
    evidence: list[dict] = field(default_factory=list)
    calls: int = 0
    cache_hits: int = 0
    cost_usd: float = 0.0
    seconds: float = 0.0
    _photo: Any = None

    # ---------------------------------------------------------------- images

    @property
    def seed_key(self) -> str:
        """What seeds decoys and option orders: the photo, not the case, so the same photo checked for the
        same food always gets the same question (and the same cached answer), in any case."""
        return Path(self.ctx.photo_path).stem or self.ctx.case_id

    @property
    def photo(self) -> PILImage.Image:
        if self._photo is None:
            with PILImage.open(self.ctx.photo_path) as im:
                self._photo = im.convert("RGB").copy()
        return self._photo

    def _jpeg(self, im: PILImage.Image) -> bytes:
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=92)
        return buf.getvalue()

    def crop(self, box: list[float]) -> PILImage.Image:
        im = self.photo
        l, t, r, b = box_to_pixels(box, *im.size)
        c = im.crop((l, t, max(r, l + 1), max(b, t + 1)))
        short = min(c.size)
        if short < MIN_CROP_SIDE:
            f = MIN_CROP_SIDE / max(short, 1)
            c = c.resize((round(c.size[0] * f), round(c.size[1] * f)), PILImage.LANCZOS)
        return c

    def outlined(self, box: list[float]) -> PILImage.Image:
        im = self.photo.copy()
        l, t, r, b = box_to_pixels(box, *im.size)
        d = ImageDraw.Draw(im)
        width = max(3, round(min(im.size) / 150))
        d.rectangle((l, t, r, b), outline=(255, 0, 255), width=width)
        scale = FULL_PHOTO_LONG_SIDE / max(im.size)
        if scale < 1:
            im = im.resize((round(im.size[0] * scale), round(im.size[1] * scale)), PILImage.LANCZOS)
        return im

    def _save_img(self, im: PILImage.Image, name: str) -> str:
        d = self.ctx.case_dir / "evidence"
        d.mkdir(parents=True, exist_ok=True)
        p = d / name
        if not p.exists():
            im.save(p, format="JPEG", quality=90)
        return str(p.relative_to(self.ctx.case_dir))

    # ---------------------------------------------------------------- calls

    def _raw_dir(self) -> Path:
        return self.ctx.case_dir / "llm_raw"

    def _ask_req(self, ask: dict, full_img: Image | None, crop_img: Image) -> Request:
        if ask["type"] == "identity":
            parts = ([full_img] if full_img else []) + [crop_img, ask["text"]]
            return Request("zoom_ask", self.llm.settings.model_vision, "zoom-ask", PROMPT_VERSION,
                           load_prompt("zoom-ask", PROMPT_VERSION), parts, ASK_SCHEMA, "low",
                           validate=lambda a: [] if isinstance(a, dict) and "choice" in a else ["needs 'choice'"],
                           raw_dir=self._raw_dir())
        keys = list(ask["options"])
        return Request("zoom_presence", self.llm.settings.model_vision, "zoom-presence", PROMPT_VERSION,
                       load_prompt("zoom-presence", PROMPT_VERSION), [crop_img, ask["text"]], _presence_schema(keys), "low",
                       validate=lambda a: [] if isinstance(a, dict) and set(keys) <= set(a.get("answers", {})) else ["answer every letter"],
                       raw_dir=self._raw_dir())

    def _decoy_req(self, items: list[str], crop_img: Image) -> Request:
        return Request("zoom_decoy", self.llm.settings.model_vision, "zoom-decoy", PROMPT_VERSION,
                       load_prompt("zoom-decoy", PROMPT_VERSION), [crop_img, "\n".join(f"- {d}" for d in items)],
                       _presence_schema(items), "low",
                       validate=lambda a: [] if isinstance(a, dict) and set(items) <= set(a.get("answers", {})) else ["answer every item"],
                       raw_dir=self._raw_dir())

    def _run(self, reqs: list[Request]) -> list[Result | Exception]:
        t0 = time.monotonic()
        out = self.llm.generate_many(reqs)
        wall = time.monotonic() - t0
        fresh = [r for r in out if isinstance(r, Result)]
        self.calls += len(reqs)
        self.cache_hits += sum(1 for r in fresh if r.cache_hit)
        self.cost_usd += sum(r.cost_usd for r in fresh)
        # charged the full original time of the batch, also on cache hits
        self.seconds += max([r.seconds for r in fresh] + [0.0]) if all(r.cache_hit for r in fresh) else wall
        return out

    def _new_id(self) -> str:
        return f"E{len(self.evidence) + 1}"

    def _store(self, rec: dict) -> dict:
        self.evidence.append(rec)
        d = self.ctx.case_dir / "evidence"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{self.path}.{rec['evidence_id']}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1))
        on_check(self.ctx.case_dir, rec)  # the case's timeline
        return rec

    # ---------------------------------------------------------------- zoom check

    def zoom_check(self, w: WatchItem, region: Any) -> dict:
        box, region_item, err = resolve_region(region, self.ctx.look)
        if err:
            return {"error": err}
        own = is_own_box(box, w.item_n, region_item, self.ctx.look) if w.kind == "extra" else False
        cbox = crop_box(box)
        crop = self.crop(cbox)
        full = self.outlined(cbox)
        eid = self._new_id()
        crop_name = self._save_img(crop, f"crop_{int(cbox[0])}_{int(cbox[1])}_{int(cbox[2])}_{int(cbox[3])}.jpg")
        crop_img = Image(self._jpeg(crop), "image/jpeg", "high", "close-up")
        full_img = Image(self._jpeg(full), "image/jpeg", "medium", "full photo, area outlined")
        if w.kind == "extra":
            foods, left_out = extra_options(w, self.ctx.sheet, self.ctx.cands, self.ctx.look)
        else:
            foods, left_out = self._foods(w), []
        ask1 = identity_ask(self.seed_key, w, foods, "zoom1")
        ask2 = identity_ask(self.seed_key, w, foods, "zoom2", avoid=[ask1["order"]])
        dec = decoys(self.seed_key, w, self.ctx.sheet, self.ctx.look, foods)
        out = self._run([self._ask_req(ask1, full_img, crop_img), self._ask_req(ask2, full_img, crop_img), self._decoy_req(dec, crop_img)])
        rec = {"evidence_id": eid, "path": self.path, "type": "zoom", "watch_id": w.watch_id, "watch_key": w.key,
               "region": region if isinstance(region, str) else box, "box": box, "crop_box": cbox, "own_box": own,
               "crop_image": crop_name, "foods": foods, "left_out": left_out, "decoys": dec,
               "asks": [ask1, ask2], "call_ids": [r.call_id if isinstance(r, Result) else None for r in out]}
        if any(isinstance(r, Exception) for r in out):
            rec.update(result="couldnt_check", reading="tool_failed", error="; ".join(str(r) for r in out if isinstance(r, Exception)))
            return self._store(rec)
        a1 = read_identity(out[0].parsed, ask1)
        a2 = read_identity(out[1].parsed, ask2)
        clean = decoys_clean(out[2].parsed.get("answers", {}))
        reading = read_zoom(w, a1, a2, clean, self.ctx.sheet)
        rec.update(answers=[a1, a2], what_i_see=[out[0].parsed.get("what_i_see", ""), out[1].parsed.get("what_i_see", "")],
                   decoy_answers=out[2].parsed.get("answers", {}), decoys_clean=clean, **reading)
        self._recipe_check(w, rec)
        return self._store(rec)

    def _recipe_check(self, w: WatchItem, rec: dict) -> None:
        """An extra's close-up on its own box names foods the recipe doesn't allow. Before that stands, the
        recipe food the item could be is set against that answer on the item's box, twice (recipe first); with
        nothing in the recipe like it, answers that can't agree on the food still confirm the extra (the mirror rule)."""
        if w.kind != "extra" or not rec.get("own_box"):
            return
        if rec.get("result") == "problem_present":
            row = recipe_first_row(w, [rec["food"]], self.ctx.sheet, self.ctx.cands)
            if row is not None:
                self._recipe_first(w, rec, row)
        elif rec.get("reading") in ("contradict", "second_disagrees"):
            mirror = mirror_reading(w, rec.get("answers", []), self.ctx.sheet, self.ctx.cands)
            if mirror:
                rec.update(mirror)

    def _recipe_first(self, w: WatchItem, rec: dict, row: dict) -> None:
        asks = recipe_first_asks(self.seed_key, w, row, rec["food"])
        full = Image(self._jpeg(self.outlined(rec["box"])), "image/jpeg", "medium", "full photo, area outlined")
        img = Image(self._jpeg(self.crop(rec["box"])), "image/jpeg", "high", "item box")  # the item's own box, no margin
        out = self._run([self._ask_req(a, full, img) for a in asks])
        rec["recipe_first"] = {"row": row["ingredient_id"], "food": rec["food"], "asks": asks,
                               "call_ids": [r.call_id if isinstance(r, Result) else None for r in out]}
        if any(isinstance(r, Exception) for r in out):
            rec.update(result="couldnt_check", reading="tool_failed", error="; ".join(str(r) for r in out if isinstance(r, Exception)))
            return
        answers = [read_identity(r.parsed, a) for r, a in zip(out, asks)]
        rec["recipe_first"].update(answers=answers, what_i_see=[r.parsed.get("what_i_see", "") for r in out])
        rec.update(read_recipe_first(*answers, asks[0]))

    # ---------------------------------------------------------------- hunt

    def _foods(self, w: WatchItem) -> list[str]:
        """The options for a looked-for food; a sauce's mixture adds one of its parts if it isn't there yet."""
        foods = target_options(w, look=self.ctx.look)
        return foods + [p for p in mixture_parts(self.ctx.sheet, w.target) if p not in foods][:1]

    def _row(self, w: WatchItem) -> dict | None:
        return sheet_row(self.ctx.sheet, w.target) if w.target else None

    def _place(self, w: WatchItem) -> str | None:
        """Where the plate search looks for a must-see food: the sheet's "where". A food the plate map
        puts in more than one place has where "other", so the search is never told to ignore mixed-in food
        when part of it is mixed in; nor is a food seen inside a mixture (sesame seeds in a topping)."""
        row = self._row(w)
        if w.side != "must_see" or seen_inside(row):
            return None
        return (row or {}).get("where")

    def _presence_round(self, w: WatchItem, tiles: list[list[float]], foods: list[str], label: str,
                        with_decoy_box: list[float] | None = None, tile_numbers: list[int] | None = None,
                        avoid: list[list[list[str]]] | None = None):
        reqs, asks, imgs = [], [], []
        nums = tile_numbers or list(range(1, len(tiles) + 1))
        place, row = self._place(w), self._row(w)
        for i, t in enumerate(tiles):
            ask = presence_ask(self.seed_key, w, foods, f"{label}:t{nums[i]}", avoid=(avoid[i] if avoid else None), place=place, row=row)
            img = Image(self._jpeg(self.crop(t)), "image/jpeg", "high", f"tile {nums[i]}")
            asks.append(ask)
            imgs.append(img)
            reqs.append(self._ask_req(ask, None, img))
        dec = None
        if with_decoy_box is not None:
            dec = decoys(self.seed_key, w, self.ctx.sheet, self.ctx.look, foods)
            reqs.append(self._decoy_req(dec, Image(self._jpeg(self.crop(with_decoy_box)), "image/jpeg", "high", "plate area")))
        return asks, dec, self._run(reqs)

    def _target_answer(self, ask: dict, res: Any, target: str) -> str:
        """The answer for the looked-for food; a "yes" to a part of its mixture is a "yes" to it."""
        if not isinstance(res, Result):
            return "error"
        said = {v: str(res.parsed.get("answers", {}).get(k, "cant_tell")).lower() for k, v in ask["options"].items()}
        parts = [said[p] for p in mixture_parts(self.ctx.sheet, target) if p in said]
        return "yes" if "yes" in parts else said.get(target, "cant_tell")

    def _closer(self, w: WatchItem, tiles: list[list[float]], answers: list[str], foods: list[str], label: str,
                deadline: float | None = None):
        """A square that answered "can't tell" gets a sharper look: its 4 quarters, each a bigger close-up.
        All quarters "no" makes the square a "no"; any "yes" makes it a "yes"; otherwise it stays "can't tell".
        Near Head QA's deadline no new look starts: the square stays "can't tell"."""
        out, log = list(answers), {}
        for i, a in enumerate(answers):
            if a != "cant_tell":
                continue
            if _late(deadline):
                log["stopped_for_time"] = True
                break
            quarters = hunt_tiles(tiles[i])
            asks, _, res = self._presence_round(w, quarters, foods, f"{label}_closer{i + 1}")
            if any(isinstance(r, Exception) for r in res):
                return answers, "error"
            qa = [self._target_answer(q, r, w.target) for q, r in zip(asks, res)]
            out[i] = "yes" if "yes" in qa else "no" if all(x == "no" for x in qa) else "cant_tell"
            log[f"{label}:tile{i + 1}"] = {"quarters": qa, "now": out[i]}
        return out, log

    def hunt(self, w: WatchItem, deadline: float | None = None) -> dict:
        """The plate search. `deadline` (a time.time() value) comes from Head QA only: no round starts that
        can't finish before it, and a search that stops early is "unsure", never "not found"."""
        if w.kind == "extra":
            return {"error": "hunt looks for an ingredient with no box; for an extra item use zoom_check with region item:<n>"}
        area = plate_area(self.ctx.look, vessel_kinds=(self._row(w) or {}).get("vessels", []))
        tiles = hunt_tiles(area)
        foods = self._foods(w)
        t = w.target
        eid = self._new_id()
        asks1, dec, out1 = self._presence_round(w, tiles, foods, "hunt1", with_decoy_box=area)
        rec: dict[str, Any] = {"evidence_id": eid, "path": self.path, "type": "hunt", "watch_id": w.watch_id, "watch_key": w.key,
                               "plate_area": area, "tiles": tiles, "foods": foods, "decoys": dec, "own_box": False}
        if any(isinstance(r, Exception) for r in out1):
            rec.update(result="couldnt_check", reading="tool_failed", error="; ".join(str(r) for r in out1 if isinstance(r, Exception)))
            return self._store(rec)
        p1 = [self._target_answer(a, r, t) for a, r in zip(asks1, out1[:4])]
        clean = decoys_clean(out1[4].parsed.get("answers", {}))
        p1, closer1 = self._closer(w, tiles, p1, foods, "hunt1", deadline)
        if closer1 == "error":
            rec.update(result="couldnt_check", reading="tool_failed", error="a closer look failed")
            return self._store(rec)
        rec.update(pass1=p1, pass1_orders=[a["order"] for a in asks1], decoy_answers=out1[4].parsed.get("answers", {}), decoys_clean=clean,
                   call_ids=[r.call_id for r in out1])
        rec["closer_looks"] = closer1 or {}
        votes = [[a] for a in p1]  # each tile's answers, in the order asked
        rec["votes"] = votes
        hits = [i for i, a in enumerate(p1) if a == "yes"]
        if _late(deadline):  # no time for the follow-up or the second pass: a person decides
            rec.update(stopped_for_time=True, calls=5, reading="unsure", result="unsure")
            return self._store(rec)
        calls, reading = 5, None
        orders = [[a["order"]] for a in asks1]
        if hits:
            i = hits[0]
            asks_f, _, out_f = self._presence_round(w, [tiles[i]], foods, "hunt_follow", tile_numbers=[i + 1],
                                                    avoid=[[asks1[i]["order"]]])
            if isinstance(out_f[0], Exception):
                rec.update(result="couldnt_check", reading="tool_failed", error=str(out_f[0]))
                return self._store(rec)
            fa = self._target_answer(asks_f[0], out_f[0], t)
            votes[i].append(fa)
            orders[i].append(asks_f[0]["order"])
            calls += 1
            rec.update(hit_tiles=[h + 1 for h in hits], followup_tile=i + 1, followup=fa, calls=calls)
            if fa == "yes":
                reading = "is_there" if clean else "unsure"
            elif _late(deadline):
                rec["stopped_for_time"] = True
                reading = "unsure"
        if reading is None:  # no "yes", or a "yes" not repeated: a second pass
            asks2, _, out2 = self._presence_round(w, tiles, foods, "hunt2", avoid=orders)
            if any(isinstance(r, Exception) for r in out2):
                rec.update(result="couldnt_check", reading="tool_failed", error="; ".join(str(r) for r in out2 if isinstance(r, Exception)))
                return self._store(rec)
            p2 = [self._target_answer(a, r, t) for a, r in zip(asks2, out2)]
            p2, closer2 = self._closer(w, tiles, p2, foods, "hunt2", deadline)
            if closer2 == "error":
                rec.update(result="couldnt_check", reading="tool_failed", error="a closer look failed")
                return self._store(rec)
            rec["closer_looks"] = {**(closer1 or {}), **(closer2 or {})}
            if rec["closer_looks"].get("stopped_for_time"):
                rec["stopped_for_time"] = True
            calls += 4
            for i, a in enumerate(p2):
                votes[i].append(a)
                orders[i].append(asks2[i]["order"])
            pass1_only = "not_found" if (all(a == "no" for a in p1) and clean) else "unsure"
            reading = read_hunt(votes, clean)
            # did the second pass change the result?
            rec.update(pass2=p2, pass2_orders=[a["order"] for a in asks2], calls=calls, pass2_changed=(pass1_only != reading), pass1_only_reading=pass1_only)
        result = map_is_there(w) if reading == "is_there" else map_not_found(w) if reading == "not_found" else "unsure"
        rec.update(reading=reading, result=result)
        return self._store(rec)

    # ---------------------------------------------------------------- second opinion

    def second_opinion(self, w: WatchItem, evidence_id: str) -> dict:
        old = next((e for e in self.evidence if e["evidence_id"] == evidence_id), None)
        if old is None:
            return {"error": f"there is no evidence {evidence_id}"}
        if old.get("watch_key") != w.key:
            return {"error": f"evidence {evidence_id} belongs to another watched item"}
        if old.get("replaced_by"):
            return {"error": f"evidence {evidence_id} was already re-asked as {old['replaced_by']}"}
        eid = self._new_id()
        if old["type"] in ("zoom", "second_opinion_zoom"):
            if old.get("result") != "unsure_waiting":
                return {"error": "a second opinion only settles a zoom that is 'unsure_waiting' (one definite answer, one can't tell)"}
            crop = self.crop(old["crop_box"])
            ask = identity_ask(self.seed_key, w, old["foods"], "zoom_second",
                               avoid=[a.get("order", []) for a in old.get("asks", [])])
            full = Image(self._jpeg(self.outlined(old["crop_box"])), "image/jpeg", "medium", "full photo, area outlined")
            out = self._run([self._ask_req(ask, full, Image(self._jpeg(crop), "image/jpeg", "high", "close-up"))])
            rec = {k: old[k] for k in ("watch_id", "watch_key", "region", "box", "crop_box", "own_box", "crop_image", "foods", "decoys")}
            rec.update(evidence_id=eid, path=self.path, type="second_opinion_zoom", replaces=evidence_id, asks=[ask])
            if isinstance(out[0], Exception):
                rec.update(result="couldnt_check", reading="tool_failed", error=str(out[0]))
                return self._store(rec)
            a = read_identity(out[0].parsed, ask)
            reading = settle_waiting(w, old["food"], a, self.ctx.sheet)
            rec.update(answers=old.get("answers", []) + [a], second_answer=a, **reading)
            self._recipe_check(w, rec)
        elif old["type"] in ("hunt", "second_opinion_hunt"):
            if old.get("reading") != "not_found" or not w.main:
                return {"error": "a second opinion on a hunt only re-checks a MAIN ingredient that was 'not found'"}
            prior = [[o for o in (old.get("pass1_orders", [None] * 4)[i], (old.get("pass2_orders") or [None] * 4)[i]) if o]
                     for i in range(len(old["tiles"]))]
            asks, _, out = self._presence_round(w, old["tiles"], old["foods"], "hunt_second", avoid=prior)
            rec = {k: old.get(k) for k in ("watch_id", "watch_key", "plate_area", "tiles", "foods", "decoys", "own_box", "pass1_orders", "pass2_orders")}
            rec.update(evidence_id=eid, path=self.path, type="second_opinion_hunt", replaces=evidence_id)
            if any(isinstance(r, Exception) for r in out):
                rec.update(result="couldnt_check", reading="tool_failed", error="; ".join(str(r) for r in out if isinstance(r, Exception)))
                return self._store(rec)
            p3 = [self._target_answer(a, r, w.target) for a, r in zip(asks, out)]
            votes = [list(v) + [p3[i]] for i, v in enumerate(_votes(old))]
            # it still says "not found" with one stray "yes" in all the looks (in one real case, 11 "no" of 12
            # ended "please check"); never "found": a second opinion only confirms a "not found" or casts doubt on it
            reading = "not_found" if read_hunt(votes, True) == "not_found" else "unsure"
            result = map_not_found(w) if reading == "not_found" else "unsure"
            rec.update(pass1=old.get("pass1"), pass2=old.get("pass2"), pass3=p3, votes=votes, reading=reading, result=result)
        else:
            return {"error": f"evidence {evidence_id} can't get a second opinion"}
        old["replaced_by"] = eid
        self._store_update(old)
        return self._store(rec)

    # ---------------------------------------------------------------- settle

    def settle(self, w: WatchItem, evidence_id: str) -> dict:
        """The Head QA settles an unclear check itself, and a person stays in the loop. One more
        look, then the majority of ALL the answers decides: at least 2 one way and more than the other way. A tie
        stays "unsure" for a person. The new record says it was settled, so the review page marks the item.
        A close-up gets a third question (a third side-by-side when the side-by-side split); a plate search gets a
        third pass over its 4 tiles."""
        old = next((e for e in self.evidence if e["evidence_id"] == evidence_id), None)
        if old is None:
            return {"error": f"there is no evidence {evidence_id}"}
        if old.get("watch_key") != w.key:
            return {"error": f"evidence {evidence_id} belongs to another watched item"}
        if old.get("replaced_by"):
            return {"error": f"evidence {evidence_id} was already re-asked as {old['replaced_by']}"}
        if old.get("result") not in ("unsure", "unsure_waiting"):
            return {"error": "settle only takes a check that ended 'unsure' or 'unsure_waiting'"}
        if old.get("decoys_clean") is False or old.get("reading") == "decoy_yes":
            return {"error": "a trick option got 'yes' in this check, so its answers can't be counted; a person decides"}
        eid = self._new_id()
        if old["type"] in ("zoom", "second_opinion_zoom"):
            rec = {k: old.get(k) for k in ("watch_id", "watch_key", "region", "box", "crop_box", "own_box", "crop_image", "foods", "decoys")}
            rec.update(evidence_id=eid, path=self.path, type="second_opinion_zoom", replaces=evidence_id)
            rf = old.get("recipe_first") or {}
            if rf.get("answers") and old.get("reading") == "recipe_first_unclear":
                ask = {**rf["asks"][0], "label": "recipe_first3"}  # the first order again, as a fresh question
                full = Image(self._jpeg(self.outlined(old["box"])), "image/jpeg", "medium", "full photo, area outlined")
                out = self._run([self._ask_req(ask, full, Image(self._jpeg(self.crop(old["box"])), "image/jpeg", "high", "item box"))])
                if isinstance(out[0], Exception):
                    rec.update(result="couldnt_check", reading="tool_failed", error=str(out[0]))
                    return self._store(rec)
                answers = rf["answers"] + [read_identity(out[0].parsed, ask)]
                n_recipe, n_food = answers.count(rf["row"]), answers.count(rf["food"])
                tally = {"no problem (the recipe's food)": n_recipe, "problem (another food)": n_food}
                rec.update(answers=old.get("answers", []), recipe_first={**rf, "answers": answers}, asks=[ask])
                if n_recipe >= 2 and n_recipe > n_food:
                    rec.update(reading="settled", result="problem_absent", food=rf["row"])
                elif n_food >= 2 and n_food > n_recipe:
                    rec.update(reading="settled", result="problem_present", food=rf["food"])
                else:
                    rec.update(reading="settle_tie", result="unsure", food=None)
            else:
                ask = identity_ask(self.seed_key, w, old["foods"], "settle", avoid=[a.get("order", []) for a in old.get("asks", [])])
                full = Image(self._jpeg(self.outlined(old["crop_box"])), "image/jpeg", "medium", "full photo, area outlined")
                out = self._run([self._ask_req(ask, full, Image(self._jpeg(self.crop(old["crop_box"])), "image/jpeg", "high", "close-up"))])
                if isinstance(out[0], Exception):
                    rec.update(result="couldnt_check", reading="tool_failed", error=str(out[0]))
                    return self._store(rec)
                answers = old.get("answers", []) + [read_identity(out[0].parsed, ask)]
                # each answer on its own, as if both asks had said it; "none of these" and "can't tell" count for nobody
                one = [read_zoom(w, a, a, True, self.ctx.sheet) for a in answers if a not in (NONE, CANT)]
                ways = {r: [x for x in one if x["result"] == r] for r in ("problem_present", "problem_absent")}
                tally = {"problem": len(ways["problem_present"]), "no problem": len(ways["problem_absent"])}
                rec.update(answers=answers, asks=[ask])
                win = next((r for r, xs in ways.items() if len(xs) >= 2 and len(xs) > len(ways[_other(r)])), None)
                if win:
                    foods = [x["food"] for x in ways[win]]
                    rec.update(reading="settled", result=win, food=max(dict.fromkeys(foods), key=foods.count))
                    self._recipe_check(w, rec)  # an extra that stands still meets the recipe's own food side by side (recipe first)
                else:
                    rec.update(reading="settle_tie", result="unsure", food=None)
        elif old["type"] in ("hunt", "second_opinion_hunt"):
            prior = [[o for o in (old.get("pass1_orders", [None] * 4)[i], (old.get("pass2_orders") or [None] * 4)[i]) if o]
                     for i in range(len(old["tiles"]))]
            asks, _, out = self._presence_round(w, old["tiles"], old["foods"], "settle", avoid=prior)
            rec = {k: old.get(k) for k in ("watch_id", "watch_key", "plate_area", "tiles", "foods", "decoys", "own_box", "pass1_orders", "pass2_orders")}
            rec.update(evidence_id=eid, path=self.path, type="second_opinion_hunt", replaces=evidence_id)
            if any(isinstance(r, Exception) for r in out):
                rec.update(result="couldnt_check", reading="tool_failed", error="; ".join(str(r) for r in out if isinstance(r, Exception)))
                return self._store(rec)
            p3 = [self._target_answer(a, r, w.target) for a, r in zip(asks, out)]
            votes = [list(v) + [p3[i]] for i, v in enumerate(_votes(old))]
            # a tile shows the food when most of its answers say yes (at least 2); the food isn't there when every tile
            # leans no; a tile that is tied keeps it unsure
            found = any(v.count("yes") >= 2 and v.count("yes") > v.count("no") for v in votes)
            gone = all(v.count("yes") < v.count("no") for v in votes)
            reading = "is_there" if found else "not_found" if gone else "unsure"
            result = map_is_there(w) if reading == "is_there" else map_not_found(w) if reading == "not_found" else "unsure"
            tally = {"tiles that lean yes": sum(1 for v in votes if v.count("yes") > v.count("no")),
                     "tiles that lean no": sum(1 for v in votes if v.count("yes") < v.count("no"))}
            rec.update(pass1=old.get("pass1"), pass2=old.get("pass2"), pass3=p3, votes=votes, reading=reading, result=result)
        else:
            return {"error": f"evidence {evidence_id} can't be settled"}
        rec["settled"] = {"by": "head_qa", "tally": tally, "decided": rec["result"] in ("problem_present", "problem_absent")}
        old["replaced_by"] = eid
        self._store_update(old)
        return self._store(rec)

    def _store_update(self, rec: dict) -> None:
        d = self.ctx.case_dir / "evidence"
        (d / f"{self.path}.{rec['evidence_id']}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1))

    def totals(self) -> dict:
        return {"calls": self.calls, "cache_hits": self.cache_hits, "cost_usd": round(self.cost_usd, 6), "seconds": round(self.seconds, 2)}
