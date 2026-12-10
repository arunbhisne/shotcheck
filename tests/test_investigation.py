"""Tests for questions, investigate, fixed_path and rules. A fake vision model, no real AI.

Every recipe, photo and answer here is made-up.
"""

import json
import re
from types import SimpleNamespace

import pytest
from PIL import Image as PILImage

from engine.config import Settings
from engine.core import candidates_from_links, link_items, recipe_foods, seen_foods, word_lists
from engine.fixed_path import fixed_focus, investigate_fixed
from engine.investigate import CaseContext, Investigation
from engine.llm import LLM, Image
from engine.questions import (
    CANT,
    NONE,
    WatchItem,
    add_focus,
    check_verdicts,
    extra_options,
    focus_from_edit_note_exact,
    hunt_tiles,
    identity_ask,
    is_own_box,
    plate_area,
    read_zoom,
    sheet_diff,
    target_options,
    verdict_from_evidence,
    watch_list_from_candidates,
)
from engine.rules import extra_severity, missing_severity, rule_keeper, write_case_file

WL = word_lists()


def row(iid, visible="must_see", main=False, source="not_stated", **kw):
    r = {"name_in_recipe": iid, "ingredient_id": iid, "kind": iid.replace("_", " "), "form": "not_stated", "cooked": "not_stated",
         "where": "not_stated", "arrangement": "not_stated", "pieces_total": 0, "looks_like": f"{iid}, made-up.",
         "visible": visible, "main": main, "source": source, "quote": ""}
    r.update(kw)
    return r


def item(n, desc, named="unknown", family="unknown", box=(100, 100, 300, 300), **kw):
    """A Photo Looker v2 item. `named` is the food the photo step named (a word-list ID, for brevity)."""
    it = {"item_n": n, "description": desc, "name": WL.name(named) if named != "unknown" else desc, "could_also_be": [],
          "family": family, "vessel": None, "side_bowl": False, "where": "on_top", "unclear_because": "clear", "box": list(box)}
    it.update(kw)
    return it


class _Matcher:
    """A text Matcher that links each item to the recipe food the photo step named (or one that looks the same)."""

    settings = SimpleNamespace(model_vision="m")

    def generate(self, req):
        sheet, look = self.sheet, self.look
        foods = {r["ingredient_id"] for r in recipe_foods(sheet)}
        out = []
        for it in look["items"]:
            seen = seen_foods(it)
            hit = next((f for s in seen for f in sorted(foods) if WL.same_look(s, f)), None)
            out.append({"item_n": it["item_n"], "reason": "made-up", "ingredient_id": hit or "",
                        "link": "none" if hit is None else ("same_food" if hit in seen else "looks_same")})
        return SimpleNamespace(parsed={"items": out}, model="m", prompt="link-text.v1", cost_usd=0.0, seconds=0.0, cache_hit=True, call_id="t")


def cands_for(sheet, look):
    """Step 4 with a Matcher that follows the photo step's own names."""
    m = _Matcher()
    m.sheet, m.look = sheet, look
    links, _ = link_items(m, sheet, look)
    return candidates_from_links(sheet, look, links)


# made-up carrot bowl: version 1 had parsley, version 2 (the target) doesn't
V2 = {"rows": [row("carrot", main=True), row("lentils", main=True), row("onion", "may_see"), row("oil", "not_delivered")]}
V1 = {"rows": V2["rows"] + [row("parsley", "must_see")]}
LOOK = {"items": [item(1, "carrot halves", "carrot", "root_veg", (300, 100, 700, 500)),
                  item(2, "lentils", "lentils", "legume", (200, 100, 900, 900)),
                  item(3, "small green leafy herb", "unknown", "leafy_herb", (150, 600, 260, 720))]}


# ---------------------------------------------------------------- a fake vision model


class FakeVision:
    """Answers zoom, presence and decoy asks from simple rules.

    identity: a function(food_names, labels) -> the name to choose (or "none of these" / "can't tell").
    presence: a function(food_names, label) -> {name: "yes"|"no"|"cant_tell"}.
    decoy_yes: names that get "yes" on decoy calls.
    """

    def __init__(self, identity=None, presence=None, decoy_yes=()):
        self.identity = identity or (lambda names, labels: "can't tell")
        self.presence = presence or (lambda names, label: {n: "no" for n in names})
        self.decoy_yes = set(decoy_yes)
        self.calls = []

    def send(self, req, extra_text=None):
        self.calls.append(req.purpose)
        labels = [p.label for p in req.parts if isinstance(p, Image)]
        text = [p for p in req.parts if isinstance(p, str)][-1]
        usage = {"prompt_token_count": 2000, "candidates_token_count": 50, "thoughts_token_count": 100}
        if req.purpose == "zoom_ask":
            opts = {k: re.sub(r" \(.*\)$", "", v) for k, v in re.findall(r"\((\w)\) (.+)", text)}
            pick = self.identity(list(opts.values()), labels)
            letter = next((k for k, v in opts.items() if v == pick), next(k for k, v in opts.items() if v == "can't tell"))
            return json.dumps({"choice": letter, "what_i_see": pick}), usage
        if req.purpose == "zoom_presence":
            opts = {k: re.sub(r" \(.*\)$", "", v) for k, v in re.findall(r"\((\w)\) (.+)", text)}
            ans = self.presence(list(opts.values()), labels[0])
            return json.dumps({"answers": {k: ans.get(v, "no") for k, v in opts.items()}}), usage
        if req.purpose == "zoom_decoy":
            items = [l[2:] for l in text.splitlines()]
            return json.dumps({"answers": {i: ("yes" if i in self.decoy_yes else "no") for i in items}}), usage
        raise AssertionError(req.purpose)


def make_inv(tmp_path, fake, sheet=V2, look=LOOK, path="fixed"):
    s = Settings(project="t", location="global", private_dir=tmp_path, budget_usd=10.0,
                 model_vision="gemini-4-carbon", model_recipe="gemini-4-carbon", model_head_qa="gemini-4-hydrogen")
    tmp_path.mkdir(parents=True, exist_ok=True)
    photo = tmp_path / "photo_0001.jpg"
    if not photo.exists():
        im = PILImage.new("RGB", (1000, 800))
        im.putdata([((x * 7) % 256, (y * 5) % 256, ((x + y) * 3) % 256) for y in range(800) for x in range(1000)])
        im.save(photo)
    cands = cands_for(sheet, look)
    ctx = CaseContext("X01", photo, sheet, look, cands, tmp_path / "case")
    return Investigation(LLM(s, transport=fake), ctx, path), cands


# ---------------------------------------------------------------- question builder and evidence table


def test_evidence_table_for_all_four_watched_types():
    extra = WatchItem("W1", "extra", "candidate", item_n=3)
    missing = WatchItem("W2", "missing", "candidate", ingredient_id="carrot", side="must_see")
    focus_na = WatchItem("W3", "focus", "edit_note", ingredient_id="parsley", side="not_allowed")
    focus_ms = WatchItem("W4", "focus", "sheet_diff", ingredient_id="carrot", side="must_see")
    assert "own box" in extra.needs["confirmed"] and "own box" in extra.needs["dropped"]
    assert "not found" in missing.needs["confirmed"] and "IS there" in missing.needs["dropped"]
    assert "IS there" in focus_na.needs["confirmed"] and "not found" in focus_na.needs["dropped"]
    assert focus_ms.needs == missing.needs


def test_focus_item_merges_into_extra_with_lowest_item_number():
    look = {"items": LOOK["items"] + [item(4, "another green herb", "unknown", "leafy_herb", (700, 700, 750, 760))]}
    cands = cands_for(V2, look)
    watch = watch_list_from_candidates(cands)
    r = add_focus(watch, V2, "parsley", "sheet_diff", "visible differs")
    assert r["result"] == "merged" and r["watch_id"] == "W1"
    assert watch[0].merged == ["parsley"] and len(watch) == 2


def test_focus_must_see_merges_into_missing_and_may_see_not_watched():
    watch = [WatchItem("W1", "missing", "candidate", ingredient_id="carrot", side="must_see")]
    assert add_focus(watch, V2, "carrot", "edit_note", "x")["result"] == "merged"
    assert add_focus(watch, V2, "onion", "edit_note", "x")["message"] == "not watched: may_see"
    assert add_focus(watch, V2, "oil", "edit_note", "x")["message"] == "not watched: not_delivered"
    r = add_focus(watch, V2, "basil", "edit_note", "x")
    assert r["result"] == "added" and watch[-1].side == "not_allowed"
    assert add_focus(watch, V2, "nonsense_id", "other", "x")["result"] == "unknown_ingredient"


def test_extra_options_reserve_two_allowed_lookalikes_even_with_a_long_maybe_list():
    sheet = {"rows": V2["rows"] + [row("coriander", "may_see"), row("chervil", "may_see")]}
    look = {"items": LOOK["items"][:2] + [item(3, "parsley", "parsley", "leafy_herb")]}
    cands = cands_for(sheet, look)
    watch = watch_list_from_candidates(cands)
    w = next(x for x in watch if x.kind == "extra")
    assert len(w.maybe) >= 5
    foods, left = extra_options(w, sheet, cands, look)
    assert foods[:2] == ["chervil", "coriander"] and "parsley" in foods and len(foods) == 5 and left


def test_merged_focus_ingredient_comes_first_in_the_maybe_part():
    cands = cands_for(V2, LOOK)
    watch = watch_list_from_candidates(cands)
    add_focus(watch, V2, "cress", "edit_note", "x")
    foods, _ = extra_options(watch[0], V2, cands, LOOK)
    assert foods[0] == "cress"


def test_same_seed_gives_same_ask_in_both_paths_regardless_of_watch_id():
    a = WatchItem("W1", "focus", "edit_note", ingredient_id="cress", side="not_allowed")
    b = WatchItem("W7", "focus", "sheet_diff", ingredient_id="cress", side="not_allowed")
    assert a.key == b.key
    foods = target_options(a)
    assert identity_ask("X01", a, foods, "zoom1") == identity_ask("X01", b, foods, "zoom1")
    assert identity_ask("X01", a, foods, "zoom1")["options"] != identity_ask("X01", a, foods, "zoom2")["options"] or len(foods) < 2


def test_repeat_asks_always_get_a_new_option_order():
    w = WatchItem("W1", "focus", "edit_note", ingredient_id="cress", side="not_allowed")
    foods = target_options(w)
    for case in ("A", "B", "C", "D", "E", "F", "G"):
        a1 = identity_ask(case, w, foods, "zoom1")
        a2 = identity_ask(case, w, foods, "zoom2", avoid=[a1["order"]])
        a3 = identity_ask(case, w, foods, "zoom_second", avoid=[a1["order"], a2["order"]])
        assert len({tuple(a1["order"]), tuple(a2["order"]), tuple(a3["order"])}) == 3


def test_every_identity_ask_offers_none_and_cant_tell_last():
    w = WatchItem("W1", "focus", "edit_note", ingredient_id="cress", side="not_allowed")
    ask = identity_ask("X01", w, target_options(w), "zoom1")
    vals = list(ask["options"].values())
    assert vals[-2:] == [NONE, CANT] and "none of these" in ask["text"]


def test_edit_note_exact_match_for_fixed_path():
    assert focus_from_edit_note_exact("remove_basil_edit") == ["basil"]
    assert "rocket" in focus_from_edit_note_exact("-rocket-leaves")
    assert focus_from_edit_note_exact(None) == []


def test_sheet_diff_marks_absent():
    d = sheet_diff(V2, V1)
    assert d == [{"ingredient_id": "parsley", "a": {"visible": "absent"}, "b": {"visible": "must_see"}, "differs": ["visible"]}]


def test_own_box_rule_is_half_the_item_box_area():
    look = {"items": [item(3, "herb", box=(100, 100, 200, 200))]}
    assert is_own_box([100, 100, 200, 200], 3, 3, look)
    assert is_own_box([90, 90, 210, 160], 3, None, look)  # covers 60% of the item's box
    assert not is_own_box([100, 100, 200, 140], 3, None, look)  # covers 40%


# ---------------------------------------------------------------- zoom reading


EXTRA = WatchItem("W1", "extra", "candidate", item_n=3)
FOCUS = WatchItem("W2", "focus", "edit_note", ingredient_id="parsley", side="not_allowed")
MISS = WatchItem("W3", "missing", "candidate", ingredient_id="carrot", side="must_see")


@pytest.mark.parametrize("w,a1,a2,clean,result", [
    (EXTRA, "parsley", "parsley", True, "problem_present"),   # not allowed by V2
    (EXTRA, "carrot", "carrot", True, "problem_absent"),       # allowed
    (EXTRA, "parsley", "cress", True, "unsure"),               # contradict
    (EXTRA, "parsley", "parsley", False, "unsure"),            # decoy yes
    (EXTRA, "parsley", CANT, True, "unsure_waiting"),
    (EXTRA, NONE, NONE, True, "unsure"),                       # food there, not any option
    (EXTRA, "parsley", NONE, True, "unsure"),
    (FOCUS, "parsley", "parsley", True, "problem_present"),    # it IS there, and not allowed
    (FOCUS, "chervil", "chervil", True, "no_conclusion"),      # this close-up isn't it
    (FOCUS, NONE, "chervil", True, "no_conclusion"),
    (FOCUS, "parsley", CANT, True, "unsure_waiting"),
    (FOCUS, "chervil", CANT, True, "no_conclusion"),           # no second opinion spent
    (MISS, "carrot", "carrot", True, "problem_absent"),        # it IS there, as expected
    (MISS, NONE, NONE, True, "no_conclusion"),                 # one close-up never proves absence
])
def test_zoom_reading_table(w, a1, a2, clean, result):
    assert read_zoom(w, a1, a2, clean, V2)["result"] == result


# ---------------------------------------------------------------- hunt geometry


def test_tiles_overlap_cover_the_area_and_hold_any_item_up_to_20_percent():
    area = [100, 200, 600, 800]
    tiles = hunt_tiles(area)
    assert len(tiles) == 4
    assert min(t[0] for t in tiles) == 100 and max(t[2] for t in tiles) == 600
    H, W = 500, 600
    for y in range(100, 600 - int(0.2 * H), 25):
        for x in range(200, 800 - int(0.2 * W), 25):
            it = [y, x, y + 0.2 * H, x + 0.2 * W]
            assert any(t[0] <= it[0] and t[1] <= it[1] and t[2] >= it[2] and t[3] >= it[3] for t in tiles), it


def test_plate_area_is_union_of_food_boxes_plus_margin():
    a = plate_area({"items": [item(1, "a", box=(100, 100, 200, 200)), item(2, "b", box=(300, 300, 400, 400))]})
    assert a == pytest.approx([70, 70, 430, 430])
    assert plate_area({"items": []}) == [0, 0, 1000, 1000]


# ---------------------------------------------------------------- investigations with the fake model


def test_zoom_confirms_an_extra_with_three_calls(tmp_path):
    fake = FakeVision(identity=lambda names, labels: "parsley")
    inv, cands = make_inv(tmp_path, fake)
    w = watch_list_from_candidates(cands)[0]
    rec = inv.zoom_check(w, "item:3")
    assert rec["result"] == "problem_present" and rec["own_box"] and rec["food"] == "parsley"
    assert sorted(fake.calls) == ["zoom_ask", "zoom_ask", "zoom_decoy"]
    assert (tmp_path / "case" / "evidence" / "fixed.E1.json").exists()


def test_bad_region_costs_nothing(tmp_path):
    fake = FakeVision()
    inv, cands = make_inv(tmp_path, fake)
    w = watch_list_from_candidates(cands)[0]
    assert "error" in inv.zoom_check(w, [500, 500, 100, 100])
    assert "error" in inv.zoom_check(w, "item:99")
    assert fake.calls == []


def test_hunt_hit_then_follow_up_is_6_calls(tmp_path):
    fake = FakeVision(presence=lambda names, label: {n: ("yes" if n == "carrot" and label == "tile 2" else "no") for n in names})
    inv, _ = make_inv(tmp_path, fake)
    w = WatchItem("W9", "missing", "candidate", ingredient_id="carrot", side="must_see", main=True)
    rec = inv.hunt(w)
    assert rec["reading"] == "is_there" and rec["result"] == "problem_absent" and rec["followup_tile"] == 2
    assert len(fake.calls) == 6


def test_hunt_two_pass_not_found_is_9_calls_and_13_with_second_opinion(tmp_path):
    fake = FakeVision()
    inv, _ = make_inv(tmp_path, fake)
    w = WatchItem("W9", "missing", "candidate", ingredient_id="carrot", side="must_see", main=True)
    rec = inv.hunt(w)
    assert rec["reading"] == "not_found" and rec["result"] == "problem_present" and len(fake.calls) == 9
    assert rec["pass2_changed"] is False
    so = inv.second_opinion(w, rec["evidence_id"])
    assert so["reading"] == "not_found" and len(fake.calls) == 13 and rec["replaced_by"] == so["evidence_id"]


def test_hunt_cant_tell_or_decoy_yes_is_unsure(tmp_path):
    fake = FakeVision(presence=lambda names, label: {n: ("cant_tell" if label == "tile 3" else "no") for n in names})
    inv, _ = make_inv(tmp_path, fake)
    w = WatchItem("W9", "missing", "candidate", ingredient_id="carrot", side="must_see")
    assert inv.hunt(w)["reading"] == "unsure"
    fake2 = FakeVision()
    fake2.decoy_yes = {"strawberries", "blueberries", "banana slices", "raspberries", "pineapple chunks", "black olives",
                       "boiled egg halves", "prawns", "sweetcorn kernels", "kidney beans", "pomegranate seeds",
                       "red cabbage", "orange segments", "grapes"}
    inv2, _ = make_inv(tmp_path / "b", fake2)
    assert inv2.hunt(WatchItem("W9", "missing", "candidate", ingredient_id="carrot", side="must_see"))["reading"] == "unsure"


def test_follow_up_cant_tell_is_unsure(tmp_path):
    state = {"n": 0}

    def pres(names, label):
        state["n"] += 1
        if label == "tile 1":
            return {n: ("yes" if n == "carrot" and state["n"] <= 4 else "cant_tell" if n == "carrot" else "no") for n in names}
        return {n: "no" for n in names}

    inv, _ = make_inv(tmp_path, FakeVision(presence=pres))
    assert inv.hunt(WatchItem("W9", "missing", "candidate", ingredient_id="carrot", side="must_see"))["reading"] == "unsure"


# the made-up bowl with a herb a photo could take for parsley or coriander, so the mirror rule stays out
HERBY = {"rows": V2["rows"] + [row("chervil", "may_see")]}


def test_second_opinion_settles_waiting_only_on_the_same_answer(tmp_path):
    # the last two answers: chervil looks like parsley, so parsley is set against the recipe's chervil, twice (recipe first)
    answers = iter(["parsley", "can't tell", "parsley", "parsley", "parsley"])
    inv, cands = make_inv(tmp_path, FakeVision(identity=lambda n, l: next(answers)), sheet=HERBY)
    w = watch_list_from_candidates(cands)[0]
    rec = inv.zoom_check(w, "item:3")
    assert rec["result"] == "unsure_waiting"
    so = inv.second_opinion(w, rec["evidence_id"])
    assert so["result"] == "problem_present"

    answers2 = iter(["parsley", "can't tell", "coriander"])
    inv2, cands2 = make_inv(tmp_path / "b", FakeVision(identity=lambda n, l: next(answers2)), sheet=HERBY)
    w2 = watch_list_from_candidates(cands2)[0]
    rec2 = inv2.zoom_check(w2, "item:3")
    assert inv2.second_opinion(w2, rec2["evidence_id"])["result"] == "unsure"


def test_second_opinion_never_overrules_contradicting_asks(tmp_path):
    answers = iter(["parsley", "coriander"])
    inv, cands = make_inv(tmp_path, FakeVision(identity=lambda n, l: next(answers)), sheet=HERBY)
    w = watch_list_from_candidates(cands)[0]
    rec = inv.zoom_check(w, "item:3")
    assert rec["result"] == "unsure"
    assert "error" in inv.second_opinion(w, rec["evidence_id"])


def test_cache_hit_in_the_other_path_is_charged_full_cost(tmp_path):
    fake = FakeVision(identity=lambda names, labels: "parsley")
    inv, cands = make_inv(tmp_path, fake, path="head_qa")
    w = watch_list_from_candidates(cands)[0]
    inv.zoom_check(w, "item:3")
    inv2 = Investigation(inv.llm, inv.ctx, "fixed")
    inv2.zoom_check(w, "item:3")
    assert len(fake.calls) == 3 and inv2.cache_hits == 3
    assert inv2.cost_usd == pytest.approx(inv.cost_usd)


# ---------------------------------------------------------------- one close-up never proves absence


def test_no_conclusion_zoom_cannot_drop_a_not_allowed_focus_or_confirm_a_must_see():
    fna = WatchItem("W1", "focus", "edit_note", ingredient_id="parsley", side="not_allowed")
    ev = [{"evidence_id": "E1", "watch_key": fna.key, "type": "zoom", "reading": "not_here", "result": "no_conclusion"}]
    assert verdict_from_evidence(fna, ev)[0] == "unsure"
    assert check_verdicts([fna], ev, [{"watch_id": "W1", "verdict": "dropped", "evidence_ids": ["E1"], "sentence": "s"}])
    ev.append({"evidence_id": "E2", "watch_key": fna.key, "type": "hunt", "reading": "not_found", "result": "problem_absent"})
    assert verdict_from_evidence(fna, ev)[0] == "dropped"
    assert check_verdicts([fna], ev, [{"watch_id": "W1", "verdict": "dropped", "evidence_ids": ["E2"], "sentence": "s"}]) == []


# ---------------------------------------------------------------- the verdict check


def _ev(eid, w, typ, reading, result, own=True):
    return {"evidence_id": eid, "watch_key": w.key, "type": typ, "reading": reading, "result": result, "own_box": own}


def test_verdict_check_rejections_and_acceptances():
    w1 = WatchItem("W1", "extra", "candidate", item_n=3)
    w2 = WatchItem("W2", "missing", "candidate", ingredient_id="carrot", side="must_see")
    ev = [_ev("E1", w1, "zoom", "definite", "problem_present"), _ev("E2", w2, "hunt", "not_found", "problem_present", False),
          _ev("E3", w1, "zoom", "definite", "problem_present", own=False)]
    good = [{"watch_id": "W1", "verdict": "confirmed", "evidence_ids": ["E1"], "sentence": "s"},
            {"watch_id": "W2", "verdict": "confirmed", "evidence_ids": ["E2"], "sentence": "s"}]
    assert check_verdicts([w1, w2], ev, good) == []
    # 1 a missing verdict
    assert any("no verdict" in p for p in check_verdicts([w1, w2], ev, good[:1]))
    # 2 a wrong value
    assert check_verdicts([w1, w2], ev, [dict(good[0], verdict="pass"), good[1]])
    # 3 evidence from another watched item
    assert any("another watched item" in p for p in check_verdicts([w1, w2], ev, [dict(good[0], evidence_ids=["E2"]), good[1]]))
    # 4 a direction that contradicts the evidence
    assert check_verdicts([w1, w2], ev, [dict(good[0], verdict="dropped"), good[1]])
    # 5 confirmed on an extra from a box that isn't its own
    assert check_verdicts([w1, w2], ev, [dict(good[0], evidence_ids=["E3"]), good[1]])
    # 6 evidence that doesn't exist
    assert check_verdicts([w1, w2], ev, [dict(good[0], evidence_ids=["E99"]), good[1]])
    # 7 conflicting evidence: only unsure is accepted
    ev2 = ev + [_ev("E4", w2, "zoom", "is_there", "problem_absent", False)]
    assert any("both ways" in p for p in check_verdicts([w1, w2], ev2, good))
    assert check_verdicts([w1, w2], ev2, [good[0], dict(good[1], verdict="unsure")]) == []
    # a re-cut of the item's own box is accepted
    ev3 = [_ev("E5", w1, "zoom", "definite", "problem_present", own=True)] + ev[1:2]
    assert check_verdicts([w1, w2], ev3, [dict(good[0], evidence_ids=["E5"]), good[1]]) == []
    # unsure is always accepted
    assert check_verdicts([w1, w2], ev, [dict(good[0], verdict="unsure"), dict(good[1], verdict="unsure")]) == []


# ---------------------------------------------------------------- rule keeper


def test_severity_rules():
    assert extra_severity("parsley", False, "photo_moved_country", V2, None)[0] == "low"
    assert extra_severity("parsley", False, "recipe_changed", V2, V1)[0] == "medium"
    assert extra_severity("feta", False, "new_photo", V2, None)[0] == "high"  # allergen
    assert extra_severity("chicken_breast", False, "new_photo", V2, None)[0] == "high"
    assert extra_severity("broccoli", False, "new_photo", V2, None)[0] == "medium"
    assert extra_severity("parsley", True, "new_photo", V2, None)[0] == "high"  # in a side bowl
    assert missing_severity(row("carrot", main=True), "carrot")[0] == "high"
    assert missing_severity(row("parsley", source="inferred"), "parsley")[0] == "low"


def test_one_flag_per_ingredient_and_unsure_has_no_severity():
    w1 = WatchItem("W1", "extra", "candidate", item_n=3)
    w2 = WatchItem("W2", "extra", "candidate", item_n=4)
    w3 = WatchItem("W3", "missing", "candidate", ingredient_id="carrot", side="must_see", main=True)
    look = {"items": LOOK["items"] + [item(4, "herb", "unknown", "leafy_herb")]}
    ev = [_ev("E1", w1, "zoom", "definite", "problem_present") | {"food": "parsley"},
          _ev("E2", w2, "zoom", "definite", "problem_present") | {"food": "parsley"}]
    verdicts = [{"watch_id": "W1", "verdict": "confirmed", "evidence_ids": ["E1"]},
                {"watch_id": "W2", "verdict": "confirmed", "evidence_ids": ["E2"]},
                {"watch_id": "W3", "verdict": "unsure", "evidence_ids": []}]
    flags = rule_keeper(verdicts, [w1, w2, w3], ev, V2, look, "photo_moved_country")
    real = [f for f in flags if f["status"] == "flag"]
    assert len(real) == 1 and real[0]["watch_ids"] == ["W1", "W2"] and real[0]["severity"] == "low"
    assert real[0]["edit_note"] == "Remove the parsley from the top of the dish. The recipe doesn't have it."
    uns = [f for f in flags if f["status"] == "unsure"]
    assert len(uns) == 1 and uns[0]["severity"] is None



def test_a_food_in_two_spots_names_every_spot_and_keeps_a_pin_for_each():
    """One flag per food, but the note and the pins cover every spot, so the photo team misses none."""
    w1 = WatchItem("W1", "extra", "candidate", item_n=4)
    w2 = WatchItem("W2", "extra", "candidate", item_n=3)
    look = {"items": LOOK["items"] + [item(4, "herb in a bowl", "unknown", "leafy_herb", (500, 850, 700, 1000), side_bowl=True)]}
    ev = [_ev("E1", w1, "zoom", "definite", "problem_present") | {"food": "parsley"},
          _ev("E2", w2, "zoom", "definite", "problem_present") | {"food": "parsley"}]
    verdicts = [{"watch_id": "W1", "verdict": "confirmed", "evidence_ids": ["E1"]},
                {"watch_id": "W2", "verdict": "confirmed", "evidence_ids": ["E2"]}]
    [f] = [f for f in rule_keeper(verdicts, [w1, w2], ev, V2, look, "new_photo") if f["status"] == "flag"]
    assert f["edit_note"] == "Remove the parsley from the side bowl and from the top of the dish. The recipe doesn't have it."
    assert f["box"] == [500, 850, 700, 1000]  # the first spot stays the flag's own
    assert f["spots"] == [{"item_n": 4, "box": [500, 850, 700, 1000]}, {"item_n": 3, "box": [150, 600, 260, 720]}]

# ---------------------------------------------------------------- the fixed path end to end (made-up)


def test_fixed_path_flags_the_herb_that_the_recipe_change_removed(tmp_path):
    fake = FakeVision(identity=lambda names, labels: "parsley" if "parsley" in names else "none of these")
    inv, cands = make_inv(tmp_path, fake)
    watch = watch_list_from_candidates(cands)
    log = fixed_focus(watch, V2, {"V1": V1}, "recipe_changed", None)
    assert log[0]["result"] == "merged"
    verdicts = investigate_fixed(inv, watch)
    assert [v["verdict"] for v in verdicts] == ["confirmed"]
    flags = rule_keeper(verdicts, watch, inv.evidence, V2, LOOK, "recipe_changed", previous=V1)
    assert [(f["kind"], f["ingredient_id"], f["severity"]) for f in flags] == [("extra", "parsley", "medium")]
    md = write_case_file({"case_id": "X01", "trigger": "recipe_changed"}, watch, inv.evidence, verdicts, flags, "rules", inv.totals())
    assert "Verdict: confirmed" in md and "Remove the parsley" in md


def test_fixed_path_photo_that_matches_passes(tmp_path):
    look = {"items": LOOK["items"][:2]}
    fake = FakeVision()
    inv, cands = make_inv(tmp_path, fake, look=look)
    watch = watch_list_from_candidates(cands)
    assert watch == []
    assert investigate_fixed(inv, watch) == [] and fake.calls == []


# ---------------------------------------------------------------- foods a photo can't tell apart


def test_same_look_foods_count_as_one():
    sheet = {"rows": [row("carrot", main=True), row("creme_fraiche", "must_see")]}
    look = {"items": [item(1, "carrot", "carrot", "root_veg"), item(2, "sour cream dollop", "sour_cream", "dairy_sauce")]}
    assert cands_for(sheet, look)["candidates"] == []  # not extra sour cream, not missing crème fraîche
    from engine.core import is_allowed
    assert is_allowed(sheet, "sour_cream") and is_allowed(sheet, "yoghurt")
    other = {"rows": [row("carrot", main=True), row("sour_cream", "must_see")]}
    assert sheet_diff(sheet, other) == []  # a same-look swap is no recipe change


def test_same_look_partner_answer_means_it_is_there():
    w = WatchItem("W1", "missing", "candidate", ingredient_id="creme_fraiche", side="must_see")
    assert "sour_cream" not in target_options(w) and "yoghurt" not in target_options(w)
    assert read_zoom(w, "sour_cream", "sour_cream", True, V2)["result"] == "problem_absent"


def test_different_looking_foods_still_differ():
    sheet = {"rows": [row("carrot", main=True), row("creme_fraiche", "must_see")]}
    look = {"items": [item(1, "carrot", "carrot", "root_veg"), item(2, "dollop", "creme_fraiche", "dairy_sauce"),
                      item(3, "grated cheese", "grated_cheese", "cheese")]}
    assert [c["kind"] for c in cands_for(sheet, look)["candidates"]] == ["extra"]


def test_hunt_options_include_similar_foods_the_photo_showed():
    look = {"items": [item(1, "cress", "cress", "leafy_herb"), item(2, "carrot", "carrot", "root_veg")]}
    w = WatchItem("W1", "missing", "candidate", ingredient_id="chives", side="must_see")
    opts = target_options(w, look=look)
    assert opts[0] == "chives" and "cress" in opts and "carrot" not in opts  # only similar-looking foods
    assert target_options(w) == opts[:3]


def test_cooked_cabbages_count_as_one():
    sheet = {"rows": [row("cabbage_pointed", main=True)]}
    look = {"items": [item(1, "cabbage", "cabbage_white", "cabbage")]}
    assert cands_for(sheet, look)["candidates"] == []


# ---------------------------------------------------------------- the link table replaces the photo step's IDs

from engine.core import Link  # noqa: E402
from engine.fixed_path import _focus_region  # noqa: E402
from engine.questions import decoys  # noqa: E402


def test_a_could_be_pair_puts_the_recipe_food_first_and_the_missing_food_zooms_the_item(tmp_path):
    sheet = {"rows": [row("carrot", main=True), row("chives")]}
    look = {"items": [item(1, "carrot", "carrot", "root_veg", (300, 100, 700, 500)),
                      item(2, "tiny green sprouts", "cress", "leafy_herb", (150, 600, 260, 720))]}
    links = [Link(1, "carrot", "same_food", "linked"), Link(2, "chives", "could_be", "needs_closeup")]
    links += [Link(None, "chives", "none", "unlinked")]
    cands = candidates_from_links(sheet, look, links)
    watch = watch_list_from_candidates(cands)
    extra, missing = watch
    assert missing.region_item == 2
    foods, _ = extra_options(extra, sheet, cands, look)
    assert foods[0] == "chives" and "cress" in foods  # the recipe food it could be, then what the photo named
    # the fixed path looks at item 2 for the chives before any hunt
    fake = FakeVision(identity=lambda names, labels: "cress" if "cress" in names else "none of these")
    inv, _ = make_inv(tmp_path, fake, sheet=sheet, look=look)
    inv.ctx.cands = cands
    verdicts = investigate_fixed(inv, watch)
    kinds = [e["type"] for e in inv.evidence if e["watch_key"] == missing.key]
    assert kinds[0] == "zoom" and inv.evidence[[e["watch_key"] for e in inv.evidence].index(missing.key)]["region"] == "item:2"
    assert "hunt" in kinds  # the close-up showed cress, not chives, so it searched the plate
    assert {v["watch_id"]: v["verdict"] for v in verdicts}[extra.watch_id] == "confirmed"


def test_the_linkers_pair_is_offered_even_when_another_item_is_linked_to_it():
    # made-up curry: the chicken in the bowl is linked; the same curry in a second pot is paired with it
    sheet = {"rows": [row("chicken_breast", main=True), row("rice", main=True)]}
    look = {"items": [item(1, "chicken pieces in sauce", "chicken_breast", "poultry", (300, 100, 700, 500)),
                      item(2, "chicken curry in a pot", "chicken_pieces", "poultry", (100, 600, 400, 900)),
                      item(3, "white rice", "rice", "grain", (500, 500, 900, 900))]}
    links = [Link(1, "chicken_breast", "same_food", "linked"), Link(2, "chicken_breast", "could_be", "needs_closeup"),
             Link(3, "rice", "same_food", "linked")]
    cands = candidates_from_links(sheet, look, links)
    (extra,) = watch_list_from_candidates(cands)
    foods, _ = extra_options(extra, sheet, cands, look)
    assert foods[0] == "chicken_breast"


def test_focus_region_reads_the_link_table_then_the_family(tmp_path):
    inv, cands = make_inv(tmp_path, FakeVision())
    w = WatchItem("W9", "focus", "edit_note", ingredient_id="lentils", side="must_see")
    assert _focus_region(inv, w) == "item:2"  # linked to lentils
    herb = WatchItem("W8", "focus", "edit_note", ingredient_id="parsley", side="not_allowed")
    assert _focus_region(inv, herb) == "item:3"  # nothing linked: the leafy-herb family


def test_decoys_avoid_foods_the_photo_step_named():
    look = {"items": [item(1, "red berries", "strawberries", "fruit")]}
    w = WatchItem("W1", "missing", "candidate", ingredient_id="carrot", side="must_see")
    assert "strawberries" not in decoys("X01", w, V2, look, ["carrot"], n=14)


def test_an_extra_food_in_a_side_bowl_is_high(tmp_path):
    w = WatchItem("W1", "extra", "candidate", item_n=4)
    look = {"items": LOOK["items"] + [item(4, "green herb in the dip", "unknown", "leafy_herb", side_bowl=True)]}
    ev = [_ev("E1", w, "zoom", "definite", "problem_present") | {"food": "parsley"}]
    flags = rule_keeper([{"watch_id": "W1", "verdict": "confirmed", "evidence_ids": ["E1"]}], [w], ev, V2, look, "sweep")
    assert flags[0]["severity"] == "high" and "side bowl" in flags[0]["edit_note"]


def test_extra_options_never_offer_two_foods_a_photo_cant_tell_apart():
    sheet = {"rows": [row("carrot", main=True), row("creme_fraiche")]}
    look = {"items": [item(1, "carrot", "carrot", "root_veg"), item(2, "white dollop", "sour_cream", "dairy_sauce")]}
    links = [Link(1, "carrot", "same_food", "linked"), Link(2, "creme_fraiche", "could_be", "needs_closeup"),
             Link(None, "creme_fraiche", "none", "unlinked")]
    cands = candidates_from_links(sheet, look, links)
    w = watch_list_from_candidates(cands)[0]
    foods, _ = extra_options(w, sheet, cands, look)
    assert foods[0] == "creme_fraiche" and "sour_cream" not in foods and "yoghurt" not in foods


def test_two_answers_a_photo_cant_tell_apart_agree_on_an_extra():
    w = WatchItem("W1", "extra", "candidate", item_n=2)
    sheet = {"rows": [row("creme_fraiche")]}
    assert read_zoom(w, "creme_fraiche", "sour_cream", True, sheet)["result"] == "problem_absent"


# ---------------------------------------------------------------- the chives fix and missing-food severity


def test_a_cant_tell_square_gets_a_closer_look_and_its_quarters_can_settle_it(tmp_path):
    seen = {"first": True}

    def presence(names, label):
        if label == "tile 1" and seen["first"]:  # the first look at square 1 can't tell; every closer look says no
            seen["first"] = False
            return {n: "cant_tell" for n in names}
        return {n: "no" for n in names}

    fake = FakeVision(presence=presence)
    inv, _ = make_inv(tmp_path, fake)
    w = WatchItem("W2", "missing", "candidate", ingredient_id="carrot", side="must_see", main=True)
    rec = inv.hunt(w)
    assert rec["reading"] == "not_found" and rec["closer_looks"]["hunt1:tile1"]["now"] == "no"


def _presence_texts(tmp_path, food):
    raws = [json.loads(p.read_text()) for p in (tmp_path / "case" / "llm_raw").glob("*.json")]
    return [r["parts"][-1]["text"] for r in raws if r.get("purpose") == "zoom_presence" and food in json.dumps(r["parts"])]


def test_the_plate_search_asks_about_the_place_the_recipe_gives(tmp_path):
    fake = FakeVision()
    sheet = {"rows": [row("carrot", main=True), row("chives", where="on_top", looks_like="fine green rings over the carrots")]}
    inv, _ = make_inv(tmp_path, fake, sheet=sheet)
    inv.hunt(WatchItem("W1", "missing", "candidate", ingredient_id="chives", side="must_see"))
    asks = _presence_texts(tmp_path, "chives")
    assert asks and all("on top of the dish" in t for t in asks)
    # the target's own look, then how the sheet says it looks on the finished plate; the finished look alone can
    # drop the colour that tells a food from a look-alike. A look-alike keeps its raw look (word lists w7)
    target = "chives (thin green hollow tubes, cut into small rings or long straws; in this dish: fine green rings over the carrots)"
    assert all(target in t for t in asks)
    assert any("dill (fine feathery" in t for t in asks)
    plain = {"rows": [row("carrot", main=True), row("lentils", main=True, looks_like="brown lentils under the carrots")]}
    inv2, _ = make_inv(tmp_path / "b", FakeVision(), sheet=plain)
    inv2.hunt(WatchItem("W1", "missing", "candidate", ingredient_id="lentils", side="must_see"))
    plain_asks = _presence_texts(tmp_path / "b", "lentils")
    assert plain_asks and all("lentils (brown lentils under the carrots)" in t for t in plain_asks)  # no look in the food list


@pytest.mark.parametrize("where", ["mixed_in", "in_side_bowl", "in_glass", "other"])
def test_the_plate_search_never_ignores_mixed_in_food_unless_the_food_sits_only_on_top(tmp_path, where):
    # the white part of a spring onion in the salsa was ruled out by "ignore anything mixed into a sauce"
    sheet = {"rows": [row("carrot", main=True), row("spring_onion", where=where)]}
    inv, _ = make_inv(tmp_path, FakeVision(), sheet=sheet)
    inv.hunt(WatchItem("W1", "missing", "candidate", ingredient_id="spring_onion", side="must_see"))
    asks = _presence_texts(tmp_path, "spring onion")
    assert asks and not any("Ignore anything mixed" in t for t in asks)


def test_the_plate_search_never_ignores_mixed_in_food_for_a_food_seen_inside_a_mixture(tmp_path):
    # seeds seen inside a topping on top take the topping's place; "ignore anything mixed into a sauce" would
    # rule out the very place they are in
    sheet = {"rows": [row("carrot", main=True, component_ids=["K1"]),
                      row("UNKNOWN:herb topping", where="on_top", component_ids=["K2"]),
                      row("sesame", where="on_top", component_ids=["K2"], goes_into=["UNKNOWN:herb topping"],
                          looks_like="sesame seeds, seen in herb topping: herbs and seeds over the carrots")]}
    inv, _ = make_inv(tmp_path, FakeVision(), sheet=sheet)
    inv.hunt(WatchItem("W1", "missing", "candidate", ingredient_id="sesame", side="must_see"))
    asks = _presence_texts(tmp_path, "sesame")
    assert asks and not any("Ignore anything mixed" in t for t in asks)
    assert all("sesame seeds (sesame seeds, seen in herb topping: herbs and seeds over the carrots)" in t for t in asks)


def test_the_plate_search_area_takes_in_a_glass_the_recipe_puts_the_food_in():
    # lemon slices in a lemonade glass; the photo step sets glass items aside, so no item box covers the glass
    look = {"items": [item(1, "salad", box=(400, 100, 800, 500))],
            "vessels": [{"n": 1, "kind": "plate", "box": [350, 50, 850, 550]}, {"n": 2, "kind": "glass", "box": [100, 700, 500, 900]}]}
    look["items"][0]["vessel"] = 1
    assert plate_area(look, vessel_kinds=["plate"]) == plate_area(look)  # a vessel holding items adds nothing
    y0, x0, y1, x1 = plate_area(look, vessel_kinds=["glass"])
    assert y0 < 100 and x1 > 900  # the glass is inside the search area
    assert plate_area(look, vessel_kinds=["glass"]) != plate_area(look)


def test_a_missing_garnish_is_medium_and_a_missing_side_bowl_is_high():
    assert missing_severity(row("chives", source="stated"), "chives")[0] == "medium"
    assert missing_severity(row("creme_fraiche", source="stated", where="in_side_bowl"), "creme_fraiche")[0] == "high"
    assert missing_severity(row("chives", source="inferred"), "chives")[0] == "low"


def test_missing_food_with_an_unsure_paired_item_still_gets_the_plate_search(tmp_path):
    """The recipe puts the herb on top; the link table paired it with herb
    flecks mixed into a dip. The close-up on those flecks says "can't tell", which can't settle what
    is on top, so the plate search must still run (in a test run the same close-up said "no conclusion" and the search found the herb missing)."""
    from engine.fixed_path import investigate_item

    fake = FakeVision()  # every close-up: "can't tell"; every square of the plate search: "no"
    inv, _ = make_inv(tmp_path, fake, sheet=V1)
    w = WatchItem("W9", "missing", "candidate", ingredient_id="parsley", side="must_see", region_item=3)
    investigate_item(inv, w)
    kinds = [e["type"] for e in inv.evidence if e.get("watch_id") == "W9"]
    assert kinds[0] == "zoom" and "hunt" in kinds
    assert verdict_from_evidence(w, inv.evidence)[0] == "confirmed"


def test_extra_options_never_offer_a_kitchen_made_dish_part_the_recipe_does_not_deliver():
    """The photo step named a drizzle "salad dressing"; since word lists w8 that
    name is the food "dressing", so the close-up offered it, picked it, and flagged "extra dressing"
    although the recipe stirs its own dressing from its ingredients. A dish part the kitchen makes
    is offered only when the recipe delivers it ready-made."""
    sheet = {"rows": [row("lettuce", main=True), row("mayonnaise", "may_see", where="mixed_in")]}
    look = {"items": [item(1, "shredded green leaves", "lettuce", "salad_leaf"),
                      item(2, "white drizzled creamy liquid", "unknown", "sauce", name="salad dressing")]}
    cands = cands_for(sheet, look)
    w = next(x for x in watch_list_from_candidates(cands) if x.kind == "extra")
    foods, left = extra_options(w, sheet, cands, look)
    assert "dressing" not in foods + left
    delivered = {"rows": sheet["rows"] + [row("dressing", "must_see", where="on_top")]}
    cands2 = cands_for(delivered, look)
    w2 = next((x for x in watch_list_from_candidates(cands2) if x.kind == "extra"), None)
    if w2 is not None:  # the Matcher may link the drizzle to the delivered dressing outright
        assert "dressing" in extra_options(w2, delivered, cands2, look)[0]


def test_questions_are_seeded_by_the_photo_so_the_same_check_asks_the_same_question(tmp_path):
    """A planted case and its base case are the same photo and recipe, but the
    seed was the case ID, so the plate search got other decoys and option orders, and a borderline
    item came out "unsure" in one and "not found" in the other. The seed is the photo now."""
    fake1, fake2 = FakeVision(), FakeVision()
    inv1, _ = make_inv(tmp_path, fake1)
    inv2, _ = make_inv(tmp_path, fake2)
    inv2.ctx = type(inv2.ctx)(**{**inv2.ctx.__dict__, "case_id": "X99", "case_dir": tmp_path / "case2"})
    w = WatchItem("W9", "missing", "candidate", ingredient_id="carrot", side="must_see")
    a, b = inv1.hunt(w), inv2.hunt(w)
    assert a["decoys"] == b["decoys"] and a["pass1_orders"] == b["pass1_orders"]


def test_a_hunt_near_head_qas_deadline_stops_after_its_first_pass_and_says_unsure(tmp_path):
    # an uncached plate search with closer looks took about 204 s and ran past n8n's 300-second
    # cut-off. Head QA's hunts now get a deadline: no new round starts that can't finish before it, and a hunt that
    # stops early is "unsure", never "not found". The fixed path passes no deadline and is unchanged
    import time
    fake = FakeVision(presence=lambda names, label: {n: ("cant_tell" if label == "tile 3" else "no") for n in names})
    inv, _ = make_inv(tmp_path, fake)
    w = WatchItem("W9", "missing", "candidate", ingredient_id="carrot", side="must_see", main=True)
    rec = inv.hunt(w, deadline=time.time() + 5)
    assert rec["reading"] == "unsure" and rec["result"] == "unsure" and rec["stopped_for_time"]
    assert len(fake.calls) == 5  # the first pass only: 4 squares and the decoy question; no closer look, no second pass
    fake2 = FakeVision()
    inv2, _ = make_inv(tmp_path / "b", fake2)
    rec2 = inv2.hunt(w, deadline=time.time() + 5)
    assert rec2["reading"] == "unsure" and len(fake2.calls) == 5  # all "no" so far, but one pass is not enough for "not found"
    fake3 = FakeVision()
    inv3, _ = make_inv(tmp_path / "c", fake3)
    assert inv3.hunt(w, deadline=time.time() + 600)["reading"] == "not_found" and len(fake3.calls) == 9  # time enough: as before


# ---------------------------------------------------------------- recipe first and the mirror rule, made-up data

from engine.questions import mirror_reading, recipe_first_row  # noqa: E402

PARSLEY_BOWL = {"rows": [row("carrot", main=True), row("lentils", main=True),
                         row("parsley", where="on_top", looks_like="chopped flat-leaf parsley over the lentils")]}


def _paired_herb(tmp_path, identity, presence=None, decoy_yes=()):
    """Item 3, a green herb the Linker paired with the recipe's parsley ("could be"), on a bowl that has parsley."""
    links = [Link(1, "carrot", "same_food", "linked"), Link(2, "lentils", "same_food", "linked"),
             Link(3, "parsley", "could_be", "needs_closeup"), Link(None, "parsley", "none", "unlinked")]
    fake = FakeVision(identity=identity, presence=presence, decoy_yes=decoy_yes)
    inv, _ = make_inv(tmp_path, fake, sheet=PARSLEY_BOWL)
    inv.ctx.cands = candidates_from_links(PARSLEY_BOWL, LOOK, links)
    extra = next(w for w in watch_list_from_candidates(inv.ctx.cands) if w.kind == "extra")
    return inv, extra, fake


def _recipe_first_texts(tmp_path):
    raws = [json.loads(p.read_text()) for p in (tmp_path / "case" / "llm_raw").glob("*.json")]
    return [r["parts"][-1]["text"] for r in raws if r.get("purpose") == "zoom_ask" and r["parts"][1].get("label") == "item box"]


def _opts(text):
    return [v for _, v in re.findall(r"^\((\w)\) (.+)$", text, re.M)]


def test_recipe_first_both_asks_picking_the_recipe_food_drop_the_extra(tmp_path):
    # the recipe's parsley was called coriander on every close-up; set side by side on its box, it is parsley
    inv, w, fake = _paired_herb(tmp_path, identity=lambda n, l: "parsley" if "item box" in l else "coriander")
    rec = inv.zoom_check(w, f"item:{w.item_n}")
    assert rec["reading"] == "recipe_first_recipe" and rec["result"] == "problem_absent" and rec["food"] == "parsley"
    assert rec["recipe_first"]["answers"] == ["parsley", "parsley"]
    t1, t2 = _recipe_first_texts(tmp_path)
    for t in (t1, t2):
        assert "It may sit anywhere" in t  # where the recipe puts a food is styling, not the question
        assert len(_opts(t)) == 4 and _opts(t)[2:] == ["none of these", "can't tell"]
        assert "parsley (flat or curly green leaves with jagged edges; in this dish: chopped flat-leaf parsley over the lentils)" in t
        assert "coriander (soft green leaves with rounded, lobed edges)" in t  # the close-up's answer, by the food list
    assert _opts(t1)[:2] == _opts(t2)[:2][::-1]  # the order swapped between the two asks
    assert sorted(fake.calls) == ["zoom_ask"] * 4 + ["zoom_decoy"]
    assert verdict_from_evidence(w, inv.evidence)[0] == "dropped"


def test_recipe_first_both_asks_picking_the_close_ups_food_confirm_the_extra_named_by_it(tmp_path):
    inv, w, _ = _paired_herb(tmp_path, identity=lambda n, l: "coriander")
    rec = inv.zoom_check(w, f"item:{w.item_n}")
    assert rec["reading"] == "recipe_first_extra" and rec["result"] == "problem_present" and rec["food"] == "coriander"
    assert verdict_from_evidence(w, inv.evidence)[0] == "confirmed"


@pytest.mark.parametrize("on_box", [["parsley", "coriander"], ["can't tell", "can't tell"], ["none of these", "none of these"]])
def test_recipe_first_anything_but_two_matching_food_answers_is_unsure(tmp_path, monkeypatch, on_box):
    monkeypatch.setenv("SHOTCHECK_MAX_CONCURRENT", "1")  # the asks run in order, so the answers below go to them in order
    box = iter(on_box)
    inv, w, _ = _paired_herb(tmp_path, identity=lambda n, l: next(box) if "item box" in l else "coriander")
    rec = inv.zoom_check(w, f"item:{w.item_n}")
    assert rec["result"] == "unsure" and verdict_from_evidence(w, inv.evidence)[0] == "unsure"


def test_recipe_first_is_a_fair_choice_not_a_leading_yes_or_no(tmp_path):
    # a planted case: both close-ups picked cress over parsley (the recipe has no cress). The recipe-first question
    # then asked "is this parsley (in the herb and almond topping)?" among easy decoys, got "yes", and the cress was
    # dropped. A model that says yes to a leading question but picks cress when both foods are offered must confirm cress
    sheet = {"rows": [row("salmon", main=True, component_ids=["K1"]),
                      row("UNKNOWN:herb and almond topping", kind="herb and almond topping",
                          looks_like="flaked almonds and chopped fresh herbs over the salmon", component_ids=["K2"]),
                      row("parsley", "may_see", component_ids=[], goes_into=["UNKNOWN:herb and almond topping"])]}
    look = {"items": [item(1, "pink fillet", "salmon", "fish", (300, 100, 700, 500)),
                      item(2, "tiny green leaves on thin stems", "cress", "leafy_herb", (150, 600, 260, 720))]}
    fake = FakeVision(identity=lambda n, l: "cress" if "cress" in n else "can't tell",
                      presence=lambda names, label: {x: ("yes" if x == "parsley" else "no") for x in names})
    inv, _ = make_inv(tmp_path, fake, sheet=sheet, look=look)
    inv.ctx.cands = candidates_from_links(sheet, look, [Link(1, "salmon", "same_food", "linked"),
                                                        Link(2, "parsley", "could_be", "needs_closeup")])
    w = next(x for x in watch_list_from_candidates(inv.ctx.cands) if x.kind == "extra")
    rec = inv.zoom_check(w, f"item:{w.item_n}")
    assert rec["result"] == "problem_present" and rec["food"] == "cress"
    assert rec["recipe_first"]["row"] == "parsley" and rec["recipe_first"]["answers"] == ["cress", "cress"]
    assert verdict_from_evidence(w, inv.evidence)[0] == "confirmed"


def test_recipe_first_without_a_pair_an_answer_that_looks_like_a_recipe_food_is_checked_first():
    # on the rules path, the recipe's hazelnuts were called almonds
    sheet = {"rows": [row("carrot", main=True), row("hazelnuts", looks_like="toasted hazelnut halves on top")]}
    w = WatchItem("W1", "extra", "candidate", item_n=3)
    assert recipe_first_row(w, ["almonds"], sheet, {"links": []})["ingredient_id"] == "hazelnuts"
    assert recipe_first_row(w, ["strawberries"], sheet, {"links": []}) is None  # nothing in the recipe like it
    sheet["rows"][1]["confusable_with"] = ["strawberries"]  # the sheet's own look-alikes count too
    assert recipe_first_row(w, ["strawberries"], sheet, {"links": []})["ingredient_id"] == "hazelnuts"


def test_recipe_first_a_raw_ingredient_is_checked_as_the_sauce_it_went_into():
    # the close-up called the recipe's BBQ sauce (ketchup and sriracha cooked together) tomato sauce
    sheet = {"rows": [row("chicken_leg", main=True, component_ids=["K1"]),
                      row("bbq_sauce", looks_like="glossy red-brown sauce on the chicken", component_ids=["K2"]),
                      row("sriracha", "wont_see", component_ids=[], goes_into=["bbq_sauce"]),
                      row("ketchup", "wont_see", component_ids=[], goes_into=["bbq_sauce"])]}
    w = WatchItem("W1", "extra", "candidate", item_n=3)
    assert "sriracha" in WL.lookalikes("tomato_sauce")
    assert recipe_first_row(w, ["tomato_sauce"], sheet, {"links": []})["ingredient_id"] == "bbq_sauce"


def test_recipe_first_a_food_still_seen_inside_a_mixture_is_asked_about_itself():
    # a planted case: cress (not in the recipe) lay on a herb and almond topping holding the recipe's parsley.
    # Asked "is this the topping?", the close-up said yes, and the cress was dropped. The question must be about the
    # parsley, shown as part of the topping; only a food blended away is checked as the mixture
    sheet = {"rows": [row("salmon", main=True, component_ids=["K1"]),
                      row("UNKNOWN:Kräuter-Mandel-Topping", kind="herb and almond topping",
                          looks_like="flaked almonds and chopped herbs over the salmon", component_ids=["K2"]),
                      row("parsley", "may_see", component_ids=[], goes_into=["UNKNOWN:Kräuter-Mandel-Topping"])]}
    w = WatchItem("W1", "extra", "candidate", item_n=3)
    r = recipe_first_row(w, ["cress"], sheet, {"links": [{"item_n": 3, "status": "needs_closeup", "ingredient_id": "parsley"}]})
    assert r["ingredient_id"] == "parsley" and "flaked almonds and chopped herbs" in r["looks_like"]


def test_mirror_a_herb_on_a_dish_with_no_herb_is_extra_even_when_the_close_ups_cant_name_it(tmp_path, monkeypatch):
    # parsley, then "can't tell", then a second opinion "can't tell", on a dish with no herb at all
    monkeypatch.setenv("SHOTCHECK_MAX_CONCURRENT", "1")  # the asks run in order, so the answers below go to them in order
    answers = iter(["parsley", "can't tell", "can't tell"])
    inv, cands = make_inv(tmp_path, FakeVision(identity=lambda n, l: next(answers)))  # V2: carrot, lentils, onion
    w = watch_list_from_candidates(cands)[0]
    rec = inv.zoom_check(w, "item:3")
    assert rec["result"] == "unsure_waiting"
    so = inv.second_opinion(w, rec["evidence_id"])
    assert so["reading"] == "mirror" and so["result"] == "problem_present" and so["food"] == "parsley"
    assert "exact food uncertain" in so["note"]
    assert verdict_from_evidence(w, inv.evidence)[0] == "confirmed"


def test_mirror_two_different_foods_the_recipe_has_nothing_like_confirm_the_extra(tmp_path):
    answers = iter(["parsley", "coriander"])
    inv, cands = make_inv(tmp_path, FakeVision(identity=lambda n, l: next(answers)))
    rec = inv.zoom_check(watch_list_from_candidates(cands)[0], "item:3")
    assert rec["reading"] == "mirror" and rec["result"] == "problem_present" and rec["food"] in ("parsley", "coriander")


def test_mirror_never_applies_near_a_recipe_food_a_pair_or_none_of_these():
    w = WatchItem("W1", "extra", "candidate", item_n=3)
    assert mirror_reading(w, ["parsley", "parsley", CANT], V2, {"links": []})["food"] == "parsley"  # most common answer
    assert mirror_reading(w, ["parsley", "coriander"], HERBY, {"links": []}) is None  # chervil looks like both
    assert mirror_reading(w, ["parsley", NONE], V2, {"links": []}) is None
    assert mirror_reading(w, [CANT, CANT], V2, {"links": []}) is None
    pair = {"links": [{"item_n": 3, "ingredient_id": "carrot", "status": "needs_closeup"}]}
    assert mirror_reading(w, ["parsley", "coriander"], V2, pair) is None  # the Linker thought it could be the carrot


# ---------------------------------------------------------------- severity and wording, made-up data


def test_a_missing_garnish_in_a_glass_belongs_to_a_drink_and_is_low():
    # lemon slices in the lemonade were rated as a missing dip, high
    assert missing_severity(row("lemon", where="in_glass", source="stated"), "lemon") == ("low", "a drink's garnish is missing")
    assert missing_severity(row("lemon", where="in_glass", main=True), "lemon")[0] == "low"  # a drink is never the dish's main food
    assert missing_severity(row("creme_fraiche", where="in_side_bowl", source="stated"), "creme_fraiche")[0] == "high"


def test_a_flag_shows_the_recipes_own_words_next_to_the_food_list_name():
    # "missing chutney" looked invented, but the box held the food under another name
    w = WatchItem("W1", "missing", "candidate", ingredient_id="teriyaki", side="must_see")
    sheet = {"rows": [row("carrot", main=True), row("teriyaki", kind="honey soy glaze", where="in_glass")]}
    ev = [_ev("E1", w, "hunt", "not_found", "problem_present")]
    flags = rule_keeper([{"watch_id": "W1", "verdict": "confirmed", "evidence_ids": ["E1"]}], [w], ev, sheet, LOOK, "new_photo")
    assert flags[0]["ingredient"] == "teriyaki sauce (honey soy glaze)"
    assert flags[0]["edit_note"].endswith(", the glass: the recipe has it.")
    plain = {"rows": [row("carrot", main=True), row("teriyaki", kind="Teriyaki sauce")]}
    assert rule_keeper([{"watch_id": "W1", "verdict": "confirmed", "evidence_ids": ["E1"]}], [w], ev, plain, LOOK, "new_photo")[0]["ingredient"] == "teriyaki sauce"


def test_an_extra_named_by_the_mirror_rule_says_the_exact_food_is_uncertain():
    w = WatchItem("W1", "extra", "candidate", item_n=3)
    ev = [_ev("E1", w, "second_opinion_zoom", "mirror", "problem_present") | {"food": "parsley", "note": "exact food uncertain (made-up)"}]
    flags = rule_keeper([{"watch_id": "W1", "verdict": "confirmed", "evidence_ids": ["E1"]}], [w], ev, V2, LOOK, "new_photo")
    assert flags[0]["ingredient_id"] == "parsley" and flags[0]["severity_reason"].endswith("; exact food uncertain (made-up)")


def test_a_general_name_counts_as_the_recipes_kind_of_it():
    # one plate map listed the same pasta as "pasta squares" and again
    # as "pasta"; the new one only as "pasta squares". "Pasta" became a must-not-show food, and the close-up's
    # "pasta" flagged extra pasta, twice. Pasta squares are pasta
    from engine.core import is_allowed
    new = {"rows": [row("pasta_squares", main=True), row("cabbage_white")]}
    old = {"rows": [row("pasta_squares", main=True), row("pasta", main=True), row("cabbage_white")]}
    assert is_allowed(new, "pasta")
    assert sheet_diff(old, new) == []
    assert add_focus([], new, "pasta", "sheet_diff", "made-up")["result"] == "not_watched"
    # only that way round: a recipe's general "pasta" doesn't allow every kind of pasta (egg noodles for penne)
    assert not is_allowed({"rows": [row("pasta", main=True)]}, "egg_noodles")


def test_trick_options_are_never_foods_like_ones_on_this_plate():
    # "red cabbage" was a trick option on a salad with red onion and purple lettuce. The model
    # rightly said "yes", and the code threw away a plate search that had found the sunflower seeds missing
    from engine.questions import decoys
    sheet = {"rows": [row("lettuce"), row("red_onion"), row("avocado"), row("sunflower_seeds")]}
    look = {"items": [item(1, "purple and green leaves", "lettuce", "salad_leaf", could_also_be=["cabbage"]),
                      item(2, "purple slivers", "red_onion", "onion"), item(3, "pale green slices", "avocado", "fruit")]}
    w = WatchItem("W1", "missing", "candidate", ingredient_id="sunflower_seeds", side="must_see")
    got = decoys("X01", w, sheet, look, ["sunflower_seeds", "pumpkin_seeds", "pine_nuts"], n=20)
    assert "red cabbage" not in got  # a look-alike of the red onion on the plate
    assert not {"strawberries", "banana slices", "pineapple chunks"} & set(got)  # the photo step put the avocado slices among fruit
    assert len(got) >= 2


def _tile_script(script):
    """Presence answers per tile, in the order asked: {"tile 2": ["no", "yes", "no"]}; any other ask says "no"."""
    seen = {}

    def pres(names, label):
        k = seen[label] = seen.get(label, -1) + 1
        said = script.get(label, [])
        ans = said[k] if k < len(said) else "no"
        return {n: (ans if n == "carrot" else "no") for n in names}
    return pres


def test_one_stray_yes_no_longer_blocks_not_found(tmp_path):
    # 7 of 8 tile answers said the food was missing and the one "yes" made the flag "please check";
    # both foods really were missing. Asking that tile again repeated the mistake, so nothing is re-asked
    w = WatchItem("W9", "missing", "candidate", ingredient_id="carrot", side="must_see", main=True)
    fake = FakeVision(presence=_tile_script({"tile 2": ["no", "yes"]}))
    inv, _ = make_inv(tmp_path / "a", fake)
    rec = inv.hunt(w)
    assert rec["reading"] == "not_found" and rec["result"] == "problem_present" and len(fake.calls) == 9
    # two stray "yes" answers are a real doubt
    inv2, _ = make_inv(tmp_path / "b", FakeVision(presence=_tile_script({"tile 2": ["no", "yes"], "tile 3": ["no", "yes"]})))
    assert inv2.hunt(w)["reading"] == "unsure"


def test_a_first_pass_yes_that_isnt_repeated_goes_on_to_the_second_pass(tmp_path):
    w = WatchItem("W9", "missing", "candidate", ingredient_id="carrot", side="must_see", main=True)
    inv, _ = make_inv(tmp_path, FakeVision(presence=_tile_script({"tile 1": ["yes", "no", "no"]})))
    rec = inv.hunt(w)
    assert rec["followup"] == "no" and rec["pass2"] == ["no"] * 4
    assert rec["reading"] == "not_found"  # tile 1: one yes, two no


def test_a_second_opinion_with_one_stray_yes_still_says_not_found(tmp_path):
    # 8 "no", then the second opinion said "yes" on one tile of 4
    w = WatchItem("W9", "missing", "candidate", ingredient_id="carrot", side="must_see", main=True)
    inv, _ = make_inv(tmp_path / "a", FakeVision(presence=_tile_script({"tile 4": ["no", "no", "yes"]})))
    rec = inv.hunt(w)
    assert inv.second_opinion(w, rec["evidence_id"])["reading"] == "not_found"
    inv2, _ = make_inv(tmp_path / "b", FakeVision(presence=_tile_script({"tile 3": ["no", "no", "yes"], "tile 4": ["no", "no", "yes"]})))
    rec2 = inv2.hunt(w)
    assert inv2.second_opinion(w, rec2["evidence_id"])["reading"] == "unsure"  # two yes: it disagrees


class _Says:
    """A text Matcher that gives the links it is told to."""

    settings = SimpleNamespace(model_vision="m")

    def __init__(self, items):
        self.items = items

    def generate(self, req):
        return SimpleNamespace(parsed={"items": self.items}, model="m", prompt="link-text.v1", cost_usd=0.0, seconds=0.0, cache_hit=True, call_id="t")


def _links(sheet, look, said):
    links, _ = link_items(_Says([{"item_n": n, "ingredient_id": iid, "link": how, "reason": "made-up"} for n, iid, how in said]), sheet, look)
    return {l.item_n: l for l in links if l.item_n}, candidates_from_links(sheet, look, links)["candidates"]


def test_a_look_alike_cut_small_is_the_recipes_food_when_nothing_else_on_the_plate_is():
    # cut into small pieces, a food loses the shape and texture that tell it from its look-alike.
    # If nothing else on the plate is the recipe's food, the look-alike item is that food. In one case, diced
    # potato called "pineapple" in both close-ups and the side-by-side, flagged extra pineapple and missing potato
    sheet = {"rows": [row("potato", form="diced"), row("lettuce")]}
    look = {"items": [item(1, "pale yellow small cubes with charred edges", "pineapple", "fruit"), item(2, "leaves", "lettuce", "salad_leaf")]}
    links, cands = _links(sheet, look, [(1, "potato", "could_be"), (2, "lettuce", "same_food")])
    assert links[1].status == "linked" and links[1].how == "cut_small" and "pineapple" in links[1].note
    assert cands == []  # no extra pineapple, no missing potato
    from engine.rules import link_notes
    assert "named pineapple" in link_notes([l.to_dict() for l in links.values()])[0]  # the case file still shows it
    # the recipe's potato is elsewhere on the plate: the pineapple item stays a question for a close-up
    look2 = {"items": look["items"] + [item(3, "golden potato cubes", "potato", "starch")]}
    links, cands = _links(sheet, look2, [(1, "potato", "could_be"), (2, "lettuce", "same_food"), (3, "potato", "same_food")])
    assert links[1].status == "needs_closeup" and [c["kind"] for c in cands] == ["extra"]
    # two spots of chopped herb paired with the recipe's parsley are both the parsley (one test case had three)
    herbs = {"rows": [row("parsley", form="minced"), row("lettuce")]}
    look3 = {"items": [item(1, "finely chopped green", "coriander", "leafy_herb"), item(2, "chopped green bits", "coriander", "leafy_herb"),
                       item(3, "leaves", "lettuce", "salad_leaf")]}
    links, cands = _links(herbs, look3, [(1, "parsley", "could_be"), (2, "parsley", "could_be"), (3, "lettuce", "same_food")])
    assert links[1].how == links[2].how == "cut_small" and cands == []


def test_the_cut_can_come_from_the_photo_and_a_whole_food_keeps_its_close_up():
    # the plate map says nothing about the basil's cut, but the photo shows "wilted leaf pieces"; the Linker
    # left the item unpaired, and the photo step named a look-alike of the basil (baby spinach)
    sheet = {"rows": [row("basil"), row("chicken_breast", main=True)]}
    look = {"items": [item(1, "dark green wilted leaf pieces", "baby_spinach", "salad_leaf"), item(2, "chicken", "chicken_breast", "poultry")]}
    links, cands = _links(sheet, look, [(2, "chicken_breast", "same_food")])
    assert links[1].ingredient_id == "basil" and links[1].how == "cut_small" and cands == []
    # whole seeds keep their shape, so pumpkin seeds for sunflower seeds is still a swap to check
    seeds = {"rows": [row("sunflower_seeds", form="seeds"), row("lettuce")]}
    look = {"items": [item(1, "dark green small flat oval seeds", "pumpkin_seeds", "seeds"), item(2, "leaves", "lettuce", "salad_leaf")]}
    links, _ = _links(seeds, look, [(1, "sunflower_seeds", "could_be"), (2, "lettuce", "same_food")])
    assert links[1].status == "needs_closeup"


def test_the_cut_rule_never_hides_a_main_protein_or_an_allergen():
    # prawns in pieces called chicken: a protein's texture still shows, and a swap of it matters most
    sheet = {"rows": [row("prawns", form="pieces", main=True), row("lettuce")]}
    look = {"items": [item(1, "pale pieces", "chicken_pieces", "poultry"), item(2, "leaves", "lettuce", "salad_leaf")]}
    links, _ = _links(sheet, look, [(1, "prawns", "could_be"), (2, "lettuce", "same_food")])
    assert links[1].status == "needs_closeup"
    # a mashed spread called hummus where the recipe has tofu spread: they differ in allergens (sesame, soy), so
    # the close-up still decides; the rule never passes a possible allergen quietly
    sheet = {"rows": [row("tofu_spread", form="mashed"), row("lettuce")]}
    look = {"items": [item(1, "pale beige spread with green specks", "hummus", "sauce"), item(2, "leaves", "lettuce", "salad_leaf")]}
    links, _ = _links(sheet, look, [(1, "tofu_spread", "could_be"), (2, "lettuce", "same_food")])
    assert links[1].status == "needs_closeup"


def test_the_cut_rule_needs_a_food_list_look_alike_and_the_recipes_own_cut():
    # the Linker paired coleslaw with the rocket ("could be"); they aren't look-alikes, and the rocket really was
    # missing (the reviewer agreed). In another case, chives paired with cress were a real swap
    sheet = {"rows": [row("rocket", form="leaves"), row("cress", form="minced"), row("lettuce")]}
    look = {"items": [item(1, "shredded cabbage in a creamy coating", "coleslaw_mix", "cabbage"),
                      item(2, "finely chopped green", "chives", "green_strands"), item(3, "leaves", "lettuce", "salad_leaf")]}
    links, _ = _links(sheet, look, [(1, "rocket", "could_be"), (2, "cress", "could_be"), (3, "lettuce", "same_food")])
    assert links[1].status == links[2].status == "needs_closeup"
    # an edited photo: sliced mushrooms added to a curry whose onion is cut as the recipe doesn't say. "Sliced" in the
    # photo isn't the recipe's cut, and an onion isn't a herb: the mushrooms stay an extra to check
    sheet = {"rows": [row("onion"), row("chicken_pieces", main=True)]}
    look = {"items": [item(1, "brown sliced button mushrooms", "mushroom", "mushroom"), item(2, "chicken", "chicken_pieces", "poultry")]}
    _, cands = _links(sheet, look, [(2, "chicken_pieces", "same_food")])
    assert [c["kind"] for c in cands] == ["extra", "missing"]
    # flecks named parsley that "could also be chives": the photo step itself isn't sure, so the
    # close-up decides whether they are the recipe's chives
    sheet = {"rows": [row("chives", form="minced"), row("pasta_squares", main=True)]}
    look = {"items": [item(1, "tiny dark green flecks", "parsley", "leafy_herb", could_also_be=["dill", "chives"]),
                      item(2, "pasta", "pasta_squares", "pasta")]}
    links, _ = _links(sheet, look, [(1, "chives", "could_be"), (2, "pasta_squares", "same_food")])
    assert links[1].status == "needs_closeup"


def _chili_mayo(mayo_visible="wont_see"):
    return {"rows": [row("rice", main=True), row("sweet_chili_sauce", form="drizzle"),
                     row("mayonnaise", mayo_visible, goes_into=["sweet_chili_sauce"] if mayo_visible == "wont_see" else [])]}


def test_a_sauce_mixed_into_another_is_seen_as_the_mixture():
    # mixed in, a sauce loses its own form and becomes the mixture. In two cases the recipe
    # stirs sweet chili sauce into mayonnaise; both close-ups rightly said "mayonnaise", and the sweet chili was
    # flagged missing
    w = WatchItem("W1", "missing", "candidate", ingredient_id="sweet_chili_sauce", side="must_see")
    assert read_zoom(w, "mayonnaise", "mayonnaise", True, _chili_mayo())["result"] == "problem_absent"
    # mayonnaise served on its own beside it is no proof of the sweet chili sauce
    assert read_zoom(w, "mayonnaise", "mayonnaise", True, _chili_mayo("must_see"))["result"] == "no_conclusion"
    # only sauces: honey in a chicken glaze doesn't make honey the chicken
    sheet = {"rows": [row("chicken_breast", main=True), row("honey", "wont_see", goes_into=["chicken_breast"])]}
    chicken = WatchItem("W2", "missing", "candidate", ingredient_id="chicken_breast", side="must_see", main=True)
    assert read_zoom(chicken, "honey", "honey", True, sheet)["result"] == "no_conclusion"


def test_the_plate_search_counts_a_yes_to_a_part_of_the_mixture(tmp_path):
    def pres(names, label):
        return {n: ("yes" if n == "mayonnaise" and label == "tile 2" else "no") for n in names}
    look = {"items": [item(1, "white dollop with chili on top", "mayonnaise", "sauce"), item(2, "rice", "rice", "grain")]}
    inv, _ = make_inv(tmp_path, FakeVision(presence=pres), sheet=_chili_mayo(), look=look)
    w = WatchItem("W1", "missing", "candidate", ingredient_id="sweet_chili_sauce", side="must_see")
    rec = inv.hunt(w)
    assert "mayonnaise" in rec["foods"] and rec["reading"] == "is_there"


def test_settle_goes_with_the_majority_of_all_answers_and_a_tie_stays_with_a_person(tmp_path):
    # the AI manager settles an unclear close-up with one more look; the majority of ALL the answers
    # decides (at least 2, and more than the other way). Chervil is the recipe's; basil isn't
    def run(third, where):
        answers = iter(["chervil", "basil", third, "basil", "basil"])
        inv, cands = make_inv(tmp_path / where, FakeVision(identity=lambda n, l: next(answers)), sheet=HERBY)
        w = watch_list_from_candidates(cands)[0]
        rec = inv.zoom_check(w, "item:3")
        assert rec["result"] == "unsure"  # chervil, then basil: they contradict
        return inv.settle(w, rec["evidence_id"]), inv, rec
    s, inv, old = run("basil", "a")
    assert s["result"] == "problem_present" and s["food"] == "basil" and s["settled"]["decided"]
    assert old["replaced_by"] == s["evidence_id"] and s["type"] == "second_opinion_zoom"  # it counts for a verdict
    s, *_ = run("chervil", "b")
    assert s["result"] == "problem_absent" and s["settled"]["tally"] == {"problem": 1, "no problem": 2}
    s, *_ = run("can't tell", "c")
    assert s["result"] == "unsure" and s["reading"] == "settle_tie" and not s["settled"]["decided"]  # a person decides


def test_settle_refuses_a_check_whose_trick_option_said_yes_and_a_settled_check(tmp_path):
    answers = iter(["chervil", "basil", "basil"])
    inv, cands = make_inv(tmp_path, FakeVision(identity=lambda n, l: next(answers), decoy_yes={"blueberries", "strawberries",
                                                                                                 "banana", "raspberries", "grapes"}), sheet=HERBY)
    w = watch_list_from_candidates(cands)[0]
    rec = inv.zoom_check(w, "item:3")
    if rec.get("reading") == "decoy_yes":
        assert "error" in inv.settle(w, rec["evidence_id"])
    answers2 = iter(["chervil", "basil", "basil"])
    inv2, cands2 = make_inv(tmp_path / "b", FakeVision(identity=lambda n, l: next(answers2)), sheet=HERBY)
    w2 = watch_list_from_candidates(cands2)[0]
    rec2 = inv2.zoom_check(w2, "item:3")
    inv2.settle(w2, rec2["evidence_id"])
    assert "error" in inv2.settle(w2, rec2["evidence_id"])  # already re-asked


def test_settle_a_plate_search_by_the_lean_of_each_tile(tmp_path):
    # one "yes" in tile 2, one in tile 3: two stray yes, so "please check"; a third pass decides by tile
    w = WatchItem("W9", "missing", "candidate", ingredient_id="carrot", side="must_see", main=True)
    inv, _ = make_inv(tmp_path / "a", FakeVision(presence=_tile_script({"tile 2": ["yes", "no", "no"], "tile 3": ["no", "yes"]})))
    rec = inv.hunt(w)
    assert rec["reading"] == "unsure"
    s = inv.settle(w, rec["evidence_id"])
    assert s["reading"] == "not_found" and s["result"] == "problem_present"  # every tile leans no: missing
    inv2, _ = make_inv(tmp_path / "b", FakeVision(presence=_tile_script({"tile 2": ["yes", "no", "no"], "tile 3": ["no", "yes", "yes"]})))
    s2 = inv2.settle(w, inv2.hunt(w)["evidence_id"])
    assert s2["reading"] == "is_there" and s2["result"] == "problem_absent"  # tile 3: yes twice, no once


def test_a_settled_item_stays_in_front_of_a_person(tmp_path):
    # a flag the AI manager settled says so; a "no problem" it settled becomes a grey line, never silent
    from engine.rules import rule_keeper
    answers = iter(["chervil", "basil", "basil", "basil", "basil"])
    inv, cands = make_inv(tmp_path / "a", FakeVision(identity=lambda n, l: next(answers)), sheet=HERBY, path="head_qa")
    w = watch_list_from_candidates(cands)[0]
    s = inv.settle(w, inv.zoom_check(w, "item:3")["evidence_id"])
    v = [{"watch_id": w.watch_id, "verdict": "confirmed", "evidence_ids": [s["evidence_id"]], "sentence": "Basil, by 2 to 1."}]
    flags = rule_keeper(v, [w], inv.evidence, HERBY, LOOK, "", path="head_qa")
    assert flags[0]["status"] == "flag" and flags[0]["settled"]["by"] == "head_qa" and "majority" in flags[0]["severity_reason"]
    answers = iter(["chervil", "basil", "chervil"])
    inv2, cands2 = make_inv(tmp_path / "b", FakeVision(identity=lambda n, l: next(answers)), sheet=HERBY, path="head_qa")
    w2 = watch_list_from_candidates(cands2)[0]
    s2 = inv2.settle(w2, inv2.zoom_check(w2, "item:3")["evidence_id"])
    v2 = [{"watch_id": w2.watch_id, "verdict": "dropped", "evidence_ids": [s2["evidence_id"]], "sentence": "Chervil, by 2 to 1."}]
    notes = rule_keeper(v2, [w2], inv2.evidence, HERBY, LOOK, "", path="head_qa")
    assert [n["status"] for n in notes] == ["note"] and notes[0]["kind"] == "settled_no_problem"


def test_a_chopped_look_alike_counted_as_the_recipes_food_leaves_a_grey_line():
    # coriander named, the recipe's parsley minced: it counts as the parsley, and the review
    # page shows a grey "look-alike, not checked" line, not a flag and not "please check"
    from engine.rules import lookalike_notes
    sheet = {"rows": [row("carrot", main=True), row("parsley", form="minced")]}
    look = {"items": [item(1, "carrot", "carrot", "root_veg"), item(2, "chopped green herb", "coriander", "leafy_herb")]}
    links = [l.to_dict() for l in _links(sheet, look, [(1, "carrot", "same_food"), (2, "", "none")])[0].values()]
    notes = lookalike_notes(links, look, sheet, "fixed")
    assert [(n["status"], n["ingredient_id"], n["kind"]) for n in notes] == [("note", "parsley", "lookalike_not_checked")]
    assert "coriander" in notes[0]["sentence"] and notes[0]["box"] == look["items"][1]["box"]
