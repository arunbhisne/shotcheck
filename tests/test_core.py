"""Tests for engine.core: word lists, boxes, sheet checks, photo prep, compare.

Every recipe and photo here is made-up (07-public-repo.md, "Before every commit").
"""


import json

import pytest
from PIL import Image as PILImage

from engine.core import box_to_pixels, intersection, is_allowed, parse_paperwork, prepare_photo, recipe_text, valid_box, word_lists

WL = word_lists()


def row(iid, visible="must_see", main=False, source="not_stated", quote="", name=None, **kw):
    r = {"name_in_recipe": name or iid, "ingredient_id": iid, "kind": iid.replace("_", " "), "form": "not_stated",
         "cooked": "not_stated", "where": "not_stated", "arrangement": "not_stated", "pieces_total": 0,
         "looks_like": f"{iid}, made-up.", "visible": visible, "main": main, "source": source, "quote": quote}
    r.update(kw)
    return r


def item(n, desc, family="unknown", box=(100, 100, 300, 300), name=None, could=(), side_bowl=False, where="mixed_in"):
    """A Photo Looker v2 item: the photo step's own words, no ingredient ID."""
    return {"item_n": n, "description": desc, "name": name or desc, "could_also_be": list(could), "family": family,
            "vessel": None, "side_bowl": side_bowl, "where": where, "unclear_because": "clear", "box": list(box)}


# made-up "roast carrot and lentil bowl", version 2 (parsley removed)
SHEET = {"rows": [
    row("carrot", main=True), row("lentils", main=True), row("onion", "may_see"),
    row("salt", "not_delivered"), row("oil", "not_delivered"),
]}


# ---- word lists

def test_word_lists_are_consistent():
    for iid, ing in WL.ingredients.items():
        assert ing["class"] in WL.classes
        for l in ing["lookalikes"]:
            assert WL.exists(l), (iid, l)


@pytest.mark.parametrize("a, b", [("hummus", "tofu_spread"), ("pork_fillet", "pork_strips"), ("leek", "spring_onion"),
                                  ("lettuce", "cabbage_savoy"), ("hazelnuts", "almonds"), ("pumpkin", "sweet_potato")])
def test_foods_a_photo_confuses_are_look_alikes_both_ways(a, b):
    # each pair was a false alarm in the 74-flag review: the recipe's food was named as the other one
    assert b in WL.lookalikes(a) and a in WL.lookalikes(b)
    assert not WL.same_look(a, b)  # still two foods: a real swap between them must stay catchable


def test_lookup_any_language_and_edit_note_fragment():
    assert WL.lookup("Rucola")[0] == "rocket"
    assert WL.lookup("arugula")[0] == "rocket"
    assert WL.lookup("Rüebli")[0] == "carrot"
    assert "parsley" in WL.lookup("remove parsley")
    assert WL.lookup("zzz") == []


def test_kitchen_basics_written_as_one_word_are_found():
    # the code-added kitchen-basics row for a one-word German vinegar
    # came out UNKNOWN, because the lists knew only "Essig" and "Balsamico"
    assert WL.lookup("Weißweinessig", limit=1) == ["vinegar"]
    assert WL.lookup("Balsamicoessig", limit=1) == ["vinegar"]
    assert WL.lookup("Gemüsebouillonpulver", limit=1) == ["stock"]


def test_peperoni_is_ambiguous_by_country():
    assert WL.ambiguous["Peperoni"]["CH"] == "bell_pepper"
    assert WL.ambiguous["Peperoni"]["DE"] == "chilli_pepper"


def test_family_block_is_the_photo_lookers_only_list():
    block = WL.family_block()
    assert "leafy_herb" in block and "parsley" not in block.split("leafy_herb")[0]
    assert "parsley:" not in block  # no ingredient IDs reach the photo step


# ---- boxes

def test_box_validation():
    assert valid_box([10, 20, 30, 40]) == []
    assert valid_box([10, 20, 30]) != []
    assert valid_box([30, 20, 10, 40]) != []  # y_min > y_max
    assert valid_box([10, 20, 30, 1200]) != []
    assert valid_box("item:3") != []


def test_box_to_pixels_clamps():
    assert box_to_pixels([0, 0, 500, 1000], 2000, 1000) == (0, 0, 2000, 500)
    assert box_to_pixels([-10, -10, 1100, 1100], 100, 100) == (0, 0, 100, 100)


def test_intersection():
    assert intersection([0, 0, 100, 100], [50, 50, 150, 150]) == 2500
    assert intersection([0, 0, 10, 10], [20, 20, 30, 30]) == 0


# ---- the plate map (Recipe Reader v3): code checks and the rows worked out from it

from engine.core import map_errors, sheet_from_map  # noqa: E402

MAP_RECIPE = {
    "title": "Glazed fish, rice, salsa and lemonade (made-up)", "country": "XX", "servings": 2,
    "ingredients": [{"name": "Salmon fillet", "amount": 2}, {"name": "Soy sauce", "amount": 30, "unit": "ml"}, {"name": "Honey"},
                    {"name": "Spring onion"}, {"name": "Tomato"}, {"name": "Rice"}, {"name": "Lemon"},
                    {"name": "Mayonnaise with black sesame"}, {"name": "Parsley or chives"}, {"name": "Chilli", "optional": True}],
    "pantry": ["Olive oil", "Salt", "Eggs"],
    "steps": ["Simmer the soy sauce and honey until glossy.", "Dice the tomato and mix in the spring onion whites.",
              "Cook the rice. Fry the salmon and the eggs in olive oil with salt.", "Brush the glaze over the salmon.",
              "Serve the dip in a small bowl. Slice the lemon into the lemonade.",
              "Scatter the spring onion greens, the herbs and the chilli."]}


def comp(cid, name, food, vessel="V1", where="not_stated", visible="must_see", main=False, source="not_stated", quote="",
         looks=None, confusable=()):
    return {"id": cid, "name": name, "food_id": food, "vessel": vessel, "where": where, "form": "not_stated", "cooked": "not_stated",
            "arrangement": "not_stated", "pieces_total": 0, "looks_like": looks or f"{name}, made-up.",
            "confusable_with": list(confusable), "visible": visible, "main": main, "source": source, "quote": quote}


def ing(name, iid, *parts, group=""):
    return {"name_in_recipe": name, "ingredient_id": iid, "alternative_group": group,
            "parts": [{"part": p, "goes_to": to, "quote": ""} for p, to in (parts or [("all", "gone")])]}


def plate_map():
    """What a good Reader answer looks like for MAP_RECIPE (made-up)."""
    return {"servings": 2,
            "vessels": [{"id": "V1", "kind": "plate", "holds": "the fish and rice", "quote": ""},
                        {"id": "V2", "kind": "side_bowl", "holds": "the dip", "quote": "Serve the dip in a small bowl."},
                        {"id": "V3", "kind": "glass", "holds": "the lemonade", "quote": ""}],
            "components": [
                comp("K1", "salmon fillet", "salmon", main=True),
                comp("K2", "honey soy glaze", "teriyaki", where="on_top", looks="Dark glossy brown glaze on the fish.",
                     confusable=("soy_sauce", "bbq_sauce")),
                comp("K3", "tomato salsa", "tomato", where="beside"),
                comp("K4", "spring onion greens", "spring_onion", where="on_top", looks="Green rings on top."),
                comp("K5", "spring onion whites", "spring_onion", where="mixed_in", visible="may_see", looks="White dice in the salsa."),
                comp("K6", "rice", "rice", where="beside", main=True),
                comp("K7", "lemon slices", "lemon", vessel="V3", where="in_side_bowl"),
                comp("K8", "sesame mayo dip", "mayonnaise", vessel="V2", where="in_side_bowl"),
                comp("K9", "herbs", "parsley", where="on_top"),
                comp("K10", "chilli", "chilli_pepper", where="on_top"),
                comp("K11", "fried egg", "egg", where="on_top")],
            "ingredients": [
                ing("Salmon fillet", "salmon", ("all", "K1")), ing("Soy sauce", "soy_sauce", ("all", "K2")),
                ing("Honey", "honey", ("all", "K2")), ing("Spring onion", "spring_onion", ("white", "K5"), ("green", "K4")),
                ing("Tomato", "tomato", ("all", "K3")), ing("Rice", "rice", ("all", "K6")), ing("Lemon", "lemon", ("slices", "K7")),
                ing("Mayonnaise with black sesame", "mayonnaise", ("all", "K8")),
                ing("Parsley or chives", "parsley", ("all", "K9"), group="A1"), ing("Chilli", "chilli_pepper", ("all", "K10")),
                ing("Olive oil", "oil"), ing("Salt", "salt"), ing("Eggs", "egg", ("all", "K11"))]}


def rows_of(sheet):
    return {r["ingredient_id"]: r for r in sheet["rows"]}


def test_a_good_map_has_no_errors_and_an_amount_in_front_of_a_line_is_forgiven():
    m = plate_map()
    assert map_errors(m, MAP_RECIPE) == []
    m["ingredients"][1]["name_in_recipe"] = "30 ml Soy sauce"
    assert map_errors(m, MAP_RECIPE) == []


def test_e1_every_ingredient_and_pantry_line_has_exactly_one_entry():
    m = plate_map()
    del m["ingredients"][-1]  # the eggs
    m["ingredients"].append(ing("Butter", "butter"))  # a line the recipe doesn't have
    m["ingredients"].append(ing("Honey", "honey", ("all", "K2")))  # a second entry for one line
    errs = map_errors(m, MAP_RECIPE)
    assert any("'Eggs' has no ingredient entry" in e for e in errs)
    assert any("'Butter' is not an ingredient or pantry line" in e for e in errs)
    assert any("'Honey' has more than one ingredient entry" in e for e in errs)


def test_e2_e3_e4_parts_components_and_vessels_must_point_at_real_things():
    m = plate_map()
    m["ingredients"][0]["parts"][0]["goes_to"] = "K99"  # nothing feeds the salmon now
    m["components"][2]["vessel"] = "V9"
    errs = map_errors(m, MAP_RECIPE)
    assert any("goes to 'K99'" in e for e in errs)  # E2
    assert any("component K1" in e and "no ingredient part" in e for e in errs)  # E3: a component from nowhere
    assert any("component K3 sits in vessel 'V9'" in e for e in errs)  # E4


def test_a_made_sauce_is_one_row_and_its_raw_ingredients_are_allowed_but_never_looked_for():
    rows = rows_of(sheet_from_map(plate_map(), MAP_RECIPE, WL))
    glaze = rows["teriyaki"]
    assert glaze["visible"] == "must_see" and glaze["name_in_recipe"] == "Soy sauce + Honey" and glaze["kind"] == "honey soy glaze"
    assert glaze["confusable_with"] == ["soy_sauce", "bbq_sauce"] and glaze["vessels"] == ["plate"]
    for raw in ("soy_sauce", "honey"):
        assert rows[raw]["visible"] == "wont_see" and rows[raw]["looks_like"] == "goes into honey soy glaze"
        assert rows[raw]["goes_into"] == ["teriyaki"]  # a close-up that names it is checked as the glaze (recipe first)
    sheet = sheet_from_map(plate_map(), MAP_RECIPE, WL)
    assert is_allowed(sheet, "soy_sauce") and is_allowed(sheet, "teriyaki")


def test_a_split_ingredient_is_one_row_that_knows_both_places():
    sp = rows_of(sheet_from_map(plate_map(), MAP_RECIPE, WL))["spring_onion"]
    assert sp["visible"] == "must_see" and sp["component_ids"] == ["K4", "K5"]
    assert sp["where"] == "other"  # on top and mixed in: no single place to tell the plate search
    assert sp["looks_like"] == "Green rings on top.; and White dice in the salsa."
    m = plate_map()
    m["components"][4]["where"] = "on_top"
    assert rows_of(sheet_from_map(m, MAP_RECIPE, WL))["spring_onion"]["where"] == "on_top"


def test_pantry_only_components_are_not_delivered_and_optional_or_either_or_ones_are_may_see():
    sheet = sheet_from_map(plate_map(), MAP_RECIPE, WL)
    rows = rows_of(sheet)
    assert rows["egg"]["visible"] == "not_delivered"  # F2: a fried egg from the pantry
    assert rows["oil"]["visible"] == "not_delivered" and rows["oil"]["looks_like"] == "gone"
    assert rows["chilli_pepper"]["visible"] == "may_see"  # F3: optional
    assert rows["parsley"]["visible"] == "may_see"  # F3: either-or
    assert any("K11" in n and "not_delivered" in n for n in sheet["check_notes"])
    assert any("K9" in n and "either-or group A1" in n for n in sheet["check_notes"])


def test_two_lines_that_replace_each_other_make_their_component_may_see():
    recipe = dict(MAP_RECIPE, ingredients=MAP_RECIPE["ingredients"] + [{"name": "Basil"}])
    m = plate_map()
    m["ingredients"].append(ing("Basil", "basil", ("all", "K9"), group="A1"))
    assert map_errors(m, recipe) == []
    assert rows_of(sheet_from_map(m, recipe, WL))["parsley"]["visible"] == "may_see"
    m["ingredients"][-1]["alternative_group"] = ""  # basil is also used: not either-or any more
    assert rows_of(sheet_from_map(m, recipe, WL))["parsley"]["visible"] == "must_see"


def test_a_food_named_inside_a_line_gets_an_allowed_row():
    sheet = sheet_from_map(plate_map(), MAP_RECIPE, WL)
    rows = rows_of(sheet)
    assert rows["sesame"]["visible"] == "may_see" and rows["sesame"]["name_in_recipe"] == "Mayonnaise with black sesame"
    assert rows["chives"]["visible"] == "may_see"
    assert rows["sesame"]["goes_into"] == ["mayonnaise"]
    assert is_allowed(sheet, "sesame")
    assert any("sesame" in n and "added as may_see" in n for n in sheet["check_notes"])


def test_a_product_name_in_quotes_names_no_food():
    recipe = dict(MAP_RECIPE, ingredients=MAP_RECIPE["ingredients"] + [{"name": "Spice mix „Sunny Paprika“"}])
    m = plate_map()
    m["ingredients"].append(ing("Spice mix „Sunny Paprika“", "spice_mix", ("all", "K1")))
    rows = rows_of(sheet_from_map(m, recipe, WL))
    assert "bell_pepper" not in rows and rows["spice_mix"]["visible"] == "wont_see"


def test_a_component_in_a_glass_is_never_in_a_side_bowl():
    sheet = sheet_from_map(plate_map(), MAP_RECIPE, WL)
    rows = rows_of(sheet)
    assert rows["lemon"]["where"] == "in_glass" and rows["lemon"]["vessels"] == ["glass"]
    assert rows["mayonnaise"]["where"] == "in_side_bowl"  # a real side bowl keeps its place
    m = plate_map()
    m["components"][9]["where"] = "in_glass"  # the chilli, on the plate
    assert rows_of(sheet_from_map(m, MAP_RECIPE, WL))["chilli_pepper"]["where"] == "other"


def test_a_quote_must_appear_word_for_word():
    m = plate_map()
    m["components"][1].update(source="stated", quote="Brush the glaze over the salmon.")
    m["components"][0].update(source="stated", quote="Grill the salmon.")
    rows = rows_of(sheet_from_map(m, MAP_RECIPE, WL))
    assert rows["teriyaki"]["source"] == "stated"
    assert rows["salmon"]["source"] == "inferred"


def test_unknown_ids_are_marked_and_listed():
    m = plate_map()
    m["components"][2]["food_id"] = "salsa_fresca"  # not in the food list
    m["ingredients"][4]["ingredient_id"] = "UNKNOWN:heirloom tomato"
    m["components"][1]["confusable_with"].append("made_up_sauce")
    sheet = sheet_from_map(m, MAP_RECIPE, WL)
    assert "UNKNOWN:tomato salsa" in sheet["unknown_ids"] and "UNKNOWN:heirloom tomato" in sheet["unknown_ids"]
    assert WL.name("UNKNOWN:tomato salsa") == "tomato salsa"  # questions and flags show the recipe's name, not the tag
    assert rows_of(sheet)["teriyaki"]["confusable_with"] == ["soy_sauce", "bbq_sauce"]


def test_the_saved_sheet_keeps_the_map_and_the_recipe_owns_pantry_and_optional():
    sheet = sheet_from_map(plate_map(), MAP_RECIPE, WL)
    by_name = {e["name_in_recipe"]: e for e in sheet["plate_map"]["ingredients"]}
    assert by_name["Eggs"]["pantry"] and not by_name["Rice"]["pantry"]
    assert by_name["Chilli"]["optional"] and not by_name["Honey"]["optional"]
    assert [e["key"] for e in sheet["plate_map"]["ingredients"]][:2] == ["I1", "I2"]
    assert len(sheet["rows"]) == len({r["ingredient_id"] for r in sheet["rows"]})  # one row per food ID


def _with_seeds(shows, line="Sesame seeds", iid="sesame", to="K8"):
    """MAP_RECIPE plus a line stirred into a component (the sesame mayo dip by default), its part showing or not."""
    recipe = dict(MAP_RECIPE, ingredients=MAP_RECIPE["ingredients"] + [{"name": line}])
    m = plate_map()
    m["ingredients"].append(ing(line, iid, ("all", to)))
    m["ingredients"][-1]["parts"][0]["shows"] = shows
    assert map_errors(m, recipe) == []
    return sheet_from_map(m, recipe, WL)


def test_a_part_still_seen_inside_a_mixture_is_looked_for_there():
    # sesame seeds stirred into a mayo dip went into the dip, so their row was wont_see and missing
    # seeds were never looked for (the reviewer marked "missing sesame" a real problem in two cases). A part that shows takes the
    # dip's visible, place and vessel, and is described as seen in the dip
    from engine.rules import missing_severity

    sheet = _with_seeds(True)
    seeds = rows_of(sheet)["sesame"]
    assert seeds["visible"] == "must_see" and seeds["where"] == "in_side_bowl" and seeds["vessels"] == ["side_bowl"]
    assert seeds["looks_like"] == "sesame seeds, seen in sesame mayo dip: sesame mayo dip, made-up." and not seeds["main"]
    missing = candidates_from_links(sheet, {"items": []}, [Link(None, "sesame", "none", "unlinked", "no item")])["candidates"]
    assert [(c["kind"], c["ingredient_id"]) for c in missing] == [("missing", "sesame")]
    # the dip has its own row and flag: missing seeds are low, where a missing dip in its bowl is high
    assert missing_severity(seeds, "sesame")[0] == "low"
    assert missing_severity(rows_of(sheet)["mayonnaise"], "mayonnaise")[0] == "high"
    hidden = rows_of(_with_seeds(False))["sesame"]  # blended in: allowed, never looked for, as before
    assert hidden["visible"] == "wont_see" and hidden["looks_like"] == "goes into sesame mayo dip"


def test_a_close_up_answer_like_a_food_seen_inside_a_mixture_is_checked_against_that_food():
    # the lesson of a planted case, for a part that shows: asked "is this the mayo dip?", a close-up says yes whatever lies in it, so
    # an answer that looks like the seeds is set against the seeds, as seen in the dip
    from engine.questions import WatchItem, recipe_first_row

    w = WatchItem("W1", "extra", "candidate", item_n=3)
    assert "nigella" in WL.lookalikes("sesame")
    assert recipe_first_row(w, ["nigella"], _with_seeds(True), {"links": []})["ingredient_id"] == "sesame"


def test_an_unknown_line_seen_inside_a_dish_is_looked_for_but_never_linked():
    # a link to an unknown line would stand on the Matcher's word alone (the code lets that through for dishes only)
    from engine.core import recipe_foods

    sheet = _with_seeds(True, line="Herb mix", iid="UNKNOWN:herb mix", to="K3")
    herbs = rows_of(sheet)["UNKNOWN:herb mix"]
    assert herbs["visible"] == "must_see" and herbs["looks_like"].startswith("herb mix, seen in tomato salsa: ")
    assert "UNKNOWN:herb mix" not in [r["ingredient_id"] for r in recipe_foods(sheet)]
    assert "UNKNOWN:tomato salsa" in [r["ingredient_id"] for r in recipe_foods(_unknown_salsa())]  # a made dish still is


def _unknown_salsa():
    m = plate_map()
    m["components"][2]["food_id"] = "salsa_fresca"  # not in the food list: an unknown made dish
    return sheet_from_map(m, MAP_RECIPE, WL)


def test_a_main_food_that_cant_be_seen_is_noted():
    m = plate_map()
    m["components"][5]["visible"] = "may_see"  # the rice, marked main
    notes = sheet_from_map(m, MAP_RECIPE, WL)["check_notes"]
    assert any("K6: marked main but visible is may_see" in n for n in notes)


def test_recipe_text_marks_optional_and_pantry():
    t = recipe_text(MAP_RECIPE)
    assert "- 30 ml Soy sauce" in t and "Chilli (optional)" in t and "From your pantry" in t and "1. Simmer" in t


# ---- allowed side

def test_allowed_side_for_all_five_visible_values():
    sheet = {"rows": [row("carrot", "must_see"), row("onion", "may_see"), row("garlic", "wont_see"),
                      row("oil", "not_delivered"), row("parsley", "must_not_see")]}
    assert is_allowed(sheet, "carrot") and is_allowed(sheet, "onion") and is_allowed(sheet, "garlic")
    assert is_allowed(sheet, "oil")
    assert not is_allowed(sheet, "parsley")
    assert not is_allowed(sheet, "cress")  # no row
    assert is_allowed(sheet, "black_pepper")  # pantry, even without a row


# ---- Step 4: the text Matcher, its guard and the link table

from types import SimpleNamespace  # noqa: E402

from engine.core import Link, WordLists, candidates_from_links, guard, link_items  # noqa: E402
from engine.llm import CouldntCheck  # noqa: E402
from engine.rules import link_notes, rule_keeper  # noqa: E402


class FakeMatcher:
    """Stands in for the LLM: returns a fixed Matcher answer, or fails like a refused call."""

    def __init__(self, answer=None):
        self.answer = answer
        self.settings = SimpleNamespace(model_vision="m")

    def generate(self, req):
        assert req.purpose == "link_items" and "the photo" not in str(req.parts).lower()
        if self.answer is None:
            raise CouldntCheck("link_items: failed twice")
        return SimpleNamespace(parsed=self.answer, model="m", prompt="link-text.v1", cost_usd=0.002, seconds=3.0,
                               cache_hit=False, call_id="t")


def ans(*links):
    return {"items": [{"item_n": n, "reason": "made-up", "link": how, "ingredient_id": iid or ""} for n, how, iid in links]}


def table(answer, sheet, look):
    links, meta = link_items(FakeMatcher(answer), sheet, look)
    return links, candidates_from_links(sheet, look, links)


def kinds(cands):
    return sorted((c["kind"], c.get("item_n") or c.get("ingredient_id")) for c in cands["candidates"])


BOWL = {"items": [item(1, "carrot halves", "root_veg"), item(2, "lentils", "legume")]}


def test_matching_photo_gives_no_candidates():
    _, cands = table(ans((1, "same_food", "carrot"), (2, "same_food", "lentils")), SHEET, BOWL)
    assert cands["candidates"] == []


def test_guard_rule_1_a_same_food_the_photo_words_dont_support_becomes_a_closeup():
    sheet = {"rows": [row("chicken_breast", main=True)]}
    look = {"items": [item(1, "fish fillet", "fish", could=["white fish"])]}
    links, cands = table(ans((1, "same_food", "chicken_breast")), sheet, look)
    assert links[0].status == "needs_closeup" and links[0].how == "could_be"
    # both stay watched: the item as an extra (offered the chicken first), the chicken as missing at item 1
    assert kinds(cands) == [("extra", 1), ("missing", "chicken_breast")]
    assert cands["candidates"][0]["pair"] == "chicken_breast" and cands["candidates"][1]["region_item"] == 1


def test_guard_rule_1_accepts_the_photo_steps_own_name_or_a_unique_family():
    sheet = {"rows": [row("chicken_breast", main=True), row("cabbage_pointed")]}
    look = {"items": [item(1, "pale meat slices", "poultry", could=["chicken breast", "turkey"]),
                      item(2, "pale green pieces", "cabbage")]}
    links, cands = table(ans((1, "same_food", "chicken_breast"), (2, "same_food", "cabbage_pointed")), sheet, look)
    assert [l.status for l in links] == ["linked", "linked"] and cands["candidates"] == []


def test_herb_gap_an_unnamed_green_herb_is_checked_when_two_recipe_herbs_could_be_it():
    sheet = {"rows": [row("carrot", main=True), row("parsley"), row("coriander")]}
    look = {"items": [item(1, "carrot", "root_veg"), item(2, "small green leaves", "leafy_herb")]}
    links, cands = table(ans((1, "same_food", "carrot"), (2, "same_food", "parsley")), sheet, look)
    assert links[1].status == "needs_closeup"
    assert ("extra", 2) in kinds(cands) and ("missing", "coriander") in kinds(cands)


def test_guard_rule_2_looks_the_same_needs_a_word_list_group():
    sheet = {"rows": [row("carrot", main=True)]}
    look = {"items": [item(1, "orange chunks", "root_veg", could=["pumpkin"])]}
    links, _ = table(ans((1, "looks_same", "carrot")), sheet, look)
    assert links[0].status == "needs_closeup"  # carrot and pumpkin aren't a same-look group


def test_d081_a_look_alike_passes_with_a_note():
    sheet = {"rows": [row("pasta_squares", main=True), row("creme_fraiche")]}
    look = {"items": [item(1, "pasta squares", "pasta"), item(2, "white creamy dollop", "dairy_sauce", name="sour cream dip")]}
    links, cands = table(ans((1, "same_food", "pasta_squares"), (2, "looks_same", "creme_fraiche")), sheet, look)
    assert links[1].status == "linked" and links[1].how == "looks_same" and cands["candidates"] == []
    assert "can't show the difference" in link_notes([l.to_dict() for l in links])[0]
    # the Matcher saying "same food" for a look-alike the photo named is labelled the same way
    links, _ = table(ans((1, "same_food", "pasta_squares"), (2, "same_food", "creme_fraiche")), sheet, look)
    assert links[1].how == "looks_same" and links[1].note


def test_d081_a_look_alike_with_another_allergen_goes_to_a_person():
    wl = WordLists({**WL.data, "same_look_groups": {"white_cubes": ["feta", "tofu"]}})  # made-up group: milk against soy
    sheet = {"rows": [row("tofu", main=True)]}
    look = {"items": [item(1, "white cubes", "cheese", name="feta")]}
    links = list(guard(ans((1, "looks_same", "tofu")), sheet, look, wl).values())
    assert links[0].status == "needs_person" and "allergens" in links[0].note
    cands = candidates_from_links(sheet, look, links, wl)
    assert cands["candidates"] == []  # a photo can't settle it: no close-up, a person decides
    flags = rule_keeper([], [], [], sheet, look, "sweep", links=cands["links"])
    assert [(f["status"], f["kind"]) for f in flags] == [("unsure", "cant_check_photo")]


def test_guard_rule_4_left_out_items_and_foods_are_checked_and_bad_numbers_are_ignored():
    look = {"items": [item(1, "carrot", "root_veg"), item(2, "brown blob")]}
    _, cands = table(ans((1, "same_food", "carrot"), (7, "same_food", "lentils"), (1, "none", "")), SHEET, look)
    assert kinds(cands) == [("extra", 2), ("missing", "lentils")]  # item 7 doesn't exist; the second answer for item 1 is ignored


def test_an_id_that_isnt_the_recipes_is_dropped():
    _, cands = table(ans((1, "same_food", "carrot"), (2, "same_food", "salmon")), SHEET, BOWL)
    assert kinds(cands) == [("extra", 2), ("missing", "lentils")]


def test_fallback_c_when_the_matcher_fails_checks_every_item_and_every_must_see_food():
    links, cands = table(None, SHEET, BOWL)
    assert all(l.how == "fallback" for l in links)
    assert kinds(cands) == [("extra", 1), ("extra", 2), ("missing", "carrot"), ("missing", "lentils")]


def test_pantry_drizzle_is_never_extra_and_may_see_never_missing():
    look = {"items": [item(1, "carrot", "root_veg"), item(2, "lentils", "legume"), item(3, "oil drizzle", "pantry")]}
    links, cands = table(ans((1, "same_food", "carrot"), (2, "same_food", "lentils"), (3, "none", "")), SHEET, look)
    assert links[2].how == "pantry" and cands["candidates"] == []


def test_a_food_the_recipe_says_must_not_show_is_extra_when_linked():
    sheet = {"rows": SHEET["rows"] + [row("parsley", "must_not_see")]}
    look = {"items": [item(1, "carrot", "root_veg"), item(2, "lentils", "legume"), item(3, "parsley", "leafy_herb")]}
    _, cands = table(ans((1, "same_food", "carrot"), (2, "same_food", "lentils"), (3, "same_food", "parsley")), sheet, look)
    assert kinds(cands) == [("extra", 3)] and cands["candidates"][0]["maybe"][0] == "parsley"


def test_an_unexplained_herb_offers_what_the_photo_named_then_its_family():
    look = {"items": [item(1, "carrot", "root_veg"), item(2, "lentils", "legume"), item(3, "small sprouts", "leafy_herb", could=["cress"])]}
    _, cands = table(ans((1, "same_food", "carrot"), (2, "same_food", "lentils"), (3, "none", "")), SHEET, look)
    extra = cands["candidates"][0]
    assert extra["maybe"][0] == "cress" and "parsley" in extra["maybe"]


def test_names_in_prefers_the_longest_name_and_reads_plurals():
    assert WL.names_in("sour cream dip") == ["sour_cream"]
    assert WL.names_in("carrots") == ["carrot"]
    assert WL.names_in("small green leaves") == []


# ---- Step 3: the Photo Looker's answer, parsed at the boundary

from engine.core import look_schema, parse_look  # noqa: E402


def test_look_schema_describes_first_names_last_and_has_no_ingredient_ids():
    props = list(look_schema()["properties"]["items"]["items"]["properties"])
    assert "ingredient_id" not in props
    assert props.index("description") < props.index("name") < props.index("could_also_be")
    assert props.index("where") < props.index("description")


def test_parse_look_numbers_things_and_works_out_the_side_bowl():
    raw = {"vessels": [{"n": 5, "kind": "plate", "box": [0, 0, 800, 800]}, {"n": 9, "kind": "side_bowl", "box": [800, 800, 990, 990]},
                       {"n": 3, "kind": "glass", "box": [0, 900, 300, 999]}],
           "packaging_visible": False, "props": ["fork"],
           "items": [{"box": [10, 10, 500, 500], "vessel": 5, "where": "mixed_in", "description": "orange, half-moons, many, fried, glossy",
                      "family": "root_veg", "unclear_because": "clear", "name": "carrot", "could_also_be": ["sweet potato", "pumpkin", "squash"]},
                     {"box": [820, 820, 980, 980], "vessel": 9, "where": "on_top", "description": "white, smooth, 1, raw, none",
                      "family": "not_a_family", "unclear_because": "very_odd", "name": "dip", "could_also_be": []},
                     {"box": [10, 910, 290, 990], "vessel": 3, "where": "cant_tell", "description": "amber liquid", "family": "unknown",
                      "unclear_because": "clear", "name": "apple juice", "could_also_be": []},
                     {"box": [100, 100, 200, 200], "vessel": 42, "where": "beside", "description": "green, sprigs, 3, raw, none",
                      "family": "leafy_herb", "unclear_because": "too_small", "name": "herb", "could_also_be": []}]}
    look = parse_look(raw)
    assert [v["n"] for v in look["vessels"]] == [1, 2, 3]
    assert [(i["item_n"], i["vessel"], i["side_bowl"]) for i in look["items"]] == [(1, 1, False), (2, 2, True), (3, None, False)]
    assert look["items"][0]["could_also_be"] == ["sweet potato", "pumpkin"]
    assert look["items"][1]["family"] == "unknown" and look["items"][1]["unclear_because"] == "clear"
    assert [i["name"] for i in look["set_aside_in_glass"]] == ["apple juice"]


# ---- the recipe wall: no example in the Photo Looker's prompt names a test-set food

from engine.core import wall_leaks  # noqa: E402
from engine.llm import load_prompt  # noqa: E402


def test_wall_leaks_finds_a_recipe_food_named_in_a_prompt():
    recipe = {"ingredients": [{"name": "Radieschen"}, {"name": "Gurke"}], "steps": []}  # made-up
    assert wall_leaks("Examples: 'bright red, thin round slices' (radish).", [recipe]) == ["radish"]
    assert wall_leaks("Examples: 'golden strips'.", [recipe]) == []


def test_photo_looker_prompt_names_no_food_from_the_test_set():
    try:
        from engine.config import load_settings
        from engine.core import TestSet
        ts = TestSet(load_settings().test_set_dir)
        recipes = [ts.recipe(p.stem) for p in (ts.root / "recipes").glob("*.json")]
    except Exception:  # noqa: BLE001 - the private test set lives outside the repo
        recipes = []
    if not recipes:
        pytest.skip("the private test set isn't on this machine")
    from engine.core import PHOTO_PROMPT_VERSION
    assert wall_leaks(load_prompt("photo-looker", PHOTO_PROMPT_VERSION), recipes) == []


# ---- photo prep (Step 2)

def test_prepare_photo_neutral_name_and_no_metadata(tmp_path):
    src = tmp_path / "XX_Y99_dish_remove_parsley_edit.jpg"
    img = PILImage.new("RGB", (40, 20), (200, 100, 50))
    exif = img.getexif()
    exif[0x010E] = "remove_parsley"  # ImageDescription
    img.save(src, exif=exif)
    p = prepare_photo(src, tmp_path / "out", "photo_0001")
    assert p.path.name == "photo_0001.jpg" and (p.width, p.height) == (40, 20)
    with PILImage.open(p.path) as out:
        assert 0x010E not in out.getexif()
    assert p.paperwork["original_name"] == src.name
    raw = p.path.read_bytes()
    assert b"remove_parsley" not in raw


def test_paperwork_pattern_comes_from_outside_the_repo():
    pat = r"^XX_Y(?P<year>\d+)_(?P<dish>[a-z]+)_(?P<note>.+?)$"
    pw = parse_paperwork("XX_Y99_dish_remove_parsley_edit.jpg", pat)
    assert pw["year"] == "99" and pw["edit_note"] == "remove_parsley_edit"
    assert parse_paperwork("x.jpg", None) == {"original_name": "x.jpg"}


def test_paperwork_pattern_lines_first_match_wins_and_numbered_groups_merge():
    # made-up naming styles: an old style with the note before the dish word, and a new style
    pats = "\n".join([
        r"^NEW_Y(?P<year>\d+)_(?:(?P<note1>edit_[a-z]+)_)?dish(?:_(?P<note2>[a-z_]+?))?_size$",
        r"^OLD(?P<year>\d{2})\d{4}_dish$",
    ])
    assert parse_paperwork("NEW_Y26_dish_remove_mint_edit_size.jpg", pats)["edit_note"] == "remove_mint_edit"
    assert parse_paperwork("NEW_Y26_edit_rocket_dish_size.jpg", pats)["edit_note"] == "edit_rocket"
    old = parse_paperwork("OLD220427_dish.jpg", pats)
    assert old["year"] == "22" and "edit_note" not in old
    assert parse_paperwork("nothing-like-it.jpg", pats) == {"original_name": "nothing-like-it.jpg"}


# ---- the plate map's form and its field guide

from engine.core import MAP_LEVELS, map_schema  # noqa: E402


def test_every_map_field_has_one_guide_entry():
    s = map_schema()["properties"]
    levels = {lv: s[lv]["items"] for lv in MAP_LEVELS}
    levels["parts"] = s["ingredients"]["items"]["properties"]["parts"]["items"]
    assert list(levels) == list(WL.field_guide)
    for lv, form in levels.items():
        assert list(form["properties"]) == list(WL.field_guide[lv]) and set(form["required"]) == set(form["properties"])
        for name, g in WL.field_guide[lv].items():
            assert g["meaning"] and g["examples"] and g["dont_use_for"] and g["read_by"], (lv, name)


def test_a_component_is_described_first_and_decided_last():
    fields = list(map_schema()["properties"]["components"]["items"]["properties"])
    assert fields.index("looks_like") < fields.index("visible") < fields.index("main") < fields.index("source")
    for f in ("food_id", "vessel", "where", "form", "cooked", "arrangement", "pieces_total"):
        assert fields.index(f) < fields.index("looks_like")
    form = map_schema()["properties"]["components"]["items"]["properties"]
    assert form["visible"]["enum"] == ["must_see", "may_see", "wont_see"]  # pantry and optional are code's to decide
    assert "in_glass" in form["where"]["enum"] and "glass" in map_schema()["properties"]["vessels"]["items"]["properties"]["kind"]["enum"]
    assert not {"pantry", "optional", "key"} & set(map_schema()["properties"]["ingredients"]["items"]["properties"])


def test_detail_words_offer_other_and_not_stated():
    for f in ("form", "cooked", "where", "arrangement"):
        words = WL.field_guide["components"][f]["words"]
        assert "other" in words and "not_stated" in words and "cant_tell" not in words, f


def test_recipe_block_prints_every_level_of_the_field_guide_not_the_photo_lists():
    block = WL.recipe_block()
    for lv, fields in WL.field_guide.items():
        assert f"== {lv.upper()} ==" in block
        for name in fields:
            assert f"\n{name}: " in block
    assert "Sauces and pastes" in block  # the sauce and paste rule sits with visible
    assert "CLASS LIST" not in block and "FAMILY LIST" not in block


def test_main_is_defined_with_rules():
    rules = " ".join(WL.field_guide["components"]["main"]["rules"])
    assert "several main vegetables" in rules and "always must_see" in rules  # visible cut vegetables are main


def test_a_made_dish_with_no_food_list_id_can_be_linked():
    # the plate map names dishes the food list doesn't have (pancakes). The Linker must see them, or a plate of
    # pancakes is flagged extra and the dish is hunted as missing. A recipe line with an unknown ID that goes into
    # something else stays out of the Linker's list. Made-up data.
    from engine.core import candidates_from_links, guard, recipe_foods

    sheet = {"rows": [
        {"ingredient_id": "UNKNOWN:Pfannkuchen", "name_in_recipe": "Mehl + Milch", "kind": "pancakes", "visible": "must_see",
         "main": True, "looks_like": "golden round pancakes, stacked", "component_ids": ["K1"]},
        {"ingredient_id": "UNKNOWN:Kräuter glatt/Schnittlauch", "name_in_recipe": "Kräuter", "kind": "herbs", "visible": "wont_see",
         "main": False, "looks_like": "goes into the topping", "component_ids": []},
        {"ingredient_id": "UNKNOWN:Pfannkuchen-Mix", "name_in_recipe": "Mix", "kind": "mix", "visible": "must_see",
         "main": False, "looks_like": "an old sheet row", }]}
    look = {"items": [{"item_n": 1, "name": "pancakes", "could_also_be": [], "family": "bread", "description": "golden rounds",
                       "where": "on_top", "box": [100, 100, 500, 500]}], "vessels": []}
    assert [r["ingredient_id"] for r in recipe_foods(sheet)] == ["UNKNOWN:Pfannkuchen"]
    links = guard({"items": [{"item_n": 1, "ingredient_id": "UNKNOWN:Pfannkuchen", "link": "same_food", "reason": "pancakes"}]}, sheet, look)
    assert links[1].status == "linked"
    cands = candidates_from_links(sheet, look, list(links.values()))
    assert not [c for c in cands["candidates"] if c["kind"] == "extra"]
    from engine.core import Link
    gone = candidates_from_links(sheet, look, [Link(None, "UNKNOWN:Pfannkuchen", "none", "unlinked", "no item")])
    assert [c["kind"] for c in gone["candidates"]] == ["missing"]  # a plate with no pancakes is still looked into


def test_the_readers_thinking_level_comes_from_the_settings():
    # a model switch (Gemini 4 too busy, Flash instead) changes the thinking level too, and a case run must ask
    # for the same level the sheets were read ahead at, or every case misses the cache
    from types import SimpleNamespace

    from engine.core import recipe_request

    recipe = {"version_id": "XX-01-bowl", "title": "Bowl", "country": "XX", "servings": 2,
              "ingredients": [{"name": "Reis"}], "pantry": [], "steps": ["Reis kochen."]}
    llm = SimpleNamespace(settings=SimpleNamespace(model_recipe="m", thinking_recipe="medium"))
    assert recipe_request(llm, recipe).thinking == "medium"
    assert recipe_request(llm, recipe, thinking="high").thinking == "high"


def test_the_recipe_reader_is_told_to_start_a_look_with_the_foods_own_colour():
    # the plate map's "tender roasted zucchini half-moons with light browned patches" had no colour, the food
    # list has no look for zucchini, and the plate search half-matched orange carrot half-moons
    assert "the food's own colour included even when no step names it" in WL.recipe_block()


def test_a_case_file_read_while_it_is_being_saved_is_never_half_written(tmp_path):
    """The progress page reads live.json while the worker saves it; a plain write let it read half a file."""
    import threading

    from engine.core import CaseStore
    st = CaseStore(tmp_path, "R")
    big = {"state": "running", "feed": ["a step that happened"] * 50000}
    st.save("L001", "live.json", big)
    stop, errors = threading.Event(), []

    def write():
        while not stop.is_set():
            st.save("L001", "live.json", big)

    w = threading.Thread(target=write)
    w.start()
    try:
        for _ in range(400):
            try:
                assert st.load("L001", "live.json")["state"] == "running"
            except json.JSONDecodeError as e:
                errors.append(e)
    finally:
        stop.set()
        w.join()
    assert errors == []
