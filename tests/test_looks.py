"""The look check: cut, count, colour, cooked state and skin side. Every recipe and photo here is made-up."""

from engine.core import word_lists
from engine.looks import add_recipe_facts, look_checks, look_flags, read_look, run_look_check, skin_side
from tests.test_investigation import FakeVision, item, make_inv, row

WL = word_lists()


def _recipe(steps_en, ingredients, servings=2):
    return {"servings": servings, "ingredients": ingredients, "steps": [], "english_for_reviewer": steps_en}


def test_the_recipe_says_which_side_of_a_fish_fillet_faces_up():
    baked = _recipe("3. Mix. / 4. Lay the salmon on the tray skin-side down; roast 12 min. / 5. Serve.", [])
    seared = _recipe("4. Fry the fish skin-side down 3 min, flip it, cook 3 min.\n5. Serve.", [])
    # turned in the pan says nothing about how it is plated: a seared, turned salmon is served flesh up
    assert skin_side(baked) == "down" and skin_side(seared) is None and skin_side(_recipe("Bake the cod.", [])) is None


def test_the_plate_map_gets_grams_per_plate_and_the_skin_side():
    sheet = {"rows": [row("salmon", form="fillet", name_in_recipe="Lachsfilet + Öl"),
                      row("chicken_leg", form="whole", name_in_recipe="500 g Hähnchenkeule in Kräutermarinade")]}
    recipe = _recipe("Roast the fish on the tray, skin-side down.",
                     [{"name": "Lachsfilet", "amount": 250, "unit": "g"}, {"name": "Hähnchenkeule in Kräutermarinade", "amount": 500, "unit": "g"}])
    add_recipe_facts(sheet, recipe)
    assert sheet["rows"][0]["grams_per_plate"] == 125 and sheet["rows"][0]["skin_side"] == "down"
    assert sheet["rows"][1]["grams_per_plate"] == 250 and "skin_side" not in sheet["rows"][1]


def test_a_halved_food_is_counted_from_the_recipes_own_count():
    # one aubergine, halved, for two plates is one half each. The Reader wrote pieces_total 2 (the
    # halves), and doubling that again expected 2 halves a plate: a false alarm
    from engine.looks import expected_count
    sheet = {"servings": 2, "rows": [row("aubergine", main=True, form="halved_lengthwise", pieces_total=2, name_in_recipe="Aubergine + Öl")]}
    add_recipe_facts(sheet, _recipe("Halve the aubergine.", [{"name": "Aubergine", "amount": 1, "unit": ""}]))
    assert sheet["rows"][0]["count_delivered"] == 1 and expected_count(sheet["rows"][0], 2, WL) == 1
    # the corn row's name starts with the garlic; the count comes from the line that names the corn
    corn = {"servings": 2, "rows": [row("corn_on_the_cob", main=True, form="halved_across", name_in_recipe="2 Stück Knoblauchzehe + 2 Stück Maiskolben")]}
    add_recipe_facts(corn, _recipe("", [{"name": "Knoblauchzehe", "amount": 3, "unit": "Stück"}, {"name": "Maiskolben", "amount": 2, "unit": "Stück"}]))
    assert corn["rows"][0]["count_delivered"] == 2 and expected_count(corn["rows"][0], 2, WL) == 2
    # without the recipe's count, a halved food isn't counted: the Reader counts halves for some foods, wholes for others
    assert expected_count(row("aubergine", form="halved_lengthwise", pieces_total=2), 2, WL) is None


def _case():
    sheet = {"servings": 2, "rows": [
        row("carrot", main=True, form="strips", cooked="steamed"),
        row("corn_on_the_cob", main=True, form="halved_across", pieces_total=2, count_delivered=2),
        row("chicken_leg", main=True, form="whole", cooked="roasted", grams_per_plate=250),
        row("bell_pepper", main=True, form="diced", name_in_recipe="rote Spitzpaprika"),
        row("salmon", main=True, form="fillet", pieces_total=2, grams_per_plate=240, skin_side="down"),
        row("parsley", form="minced")]}
    look = {"vessels": [{"n": 1, "kind": "plate", "box": [0, 0, 1000, 1000]}], "items": [
        item(1, "orange root", "carrot", "root_veg", (100, 100, 300, 300)), item(2, "corn", "corn_on_the_cob", "fruit_veg", (300, 300, 500, 500)),
        item(3, "chicken leg", "chicken_leg", "poultry", (500, 500, 700, 700)), item(4, "pepper", "bell_pepper", "fruit_veg", (100, 500, 300, 700)),
        item(5, "salmon", "salmon", "fish", (500, 100, 700, 300)), item(6, "green specks", "parsley", "leafy_herb", (700, 700, 800, 800))]}
    links = [{"item_n": n, "ingredient_id": i, "status": "linked", "how": "same_food"} for n, i in
             [(1, "carrot"), (2, "corn_on_the_cob"), (3, "chicken_leg"), (4, "bell_pepper"), (5, "salmon"), (6, "parsley")]]
    return sheet, look, links


def test_one_question_per_detail_the_recipe_states_for_a_main_food():
    sheet, look, links = _case()
    got = {(c["kind"], c["ingredient_id"]): c for c in look_checks(sheet, look, links)}
    assert set(got) == {("cut", "carrot"), ("count", "corn_on_the_cob"), ("count", "chicken_leg"), ("cooked", "chicken_leg"),
                        ("colour", "bell_pepper"), ("cut", "bell_pepper"), ("count", "salmon"), ("skin", "salmon")}
    # size isn't asked: one photo has nothing of known size to judge it by
    assert got[("count", "corn_on_the_cob")]["expected"] == "2 per plate"  # one cob each, cut in half
    assert got[("count", "chicken_leg")]["expected"] == "1 per plate"  # 250 g a plate, one leg
    # a fillet sliced for serving is one piece (a test case counted 6 slices of one chicken breast); halves count as two
    assert "slices or parts counts as one piece" in got[("count", "salmon")]["question"]
    assert "half counts as two" in got[("count", "corn_on_the_cob")]["question"]
    assert got[("colour", "bell_pepper")]["flag_if"] == ["yellow", "green", "orange"]  # "rote": red
    assert got[("skin", "salmon")]["flag_if"] == ["skin"]  # baked skin side down: the flesh shows
    # a fried vegetable isn't asked raw or cooked: fried onion looks raw in a photo; fried meat is asked
    onion = {"servings": 2, "rows": [row("red_onion", main=True, form="strips", cooked="fried"),
                                     row("chicken_breast", main=True, form="fillet", cooked="fried")]}
    seen = [item(1, "onion", "red_onion", "allium", (0, 0, 200, 200)), item(2, "chicken", "chicken_breast", "poultry", (300, 300, 600, 600))]
    asked = {(c["kind"], c["ingredient_id"]) for c in look_checks(onion, {**look, "items": seen},
             [{"item_n": 1, "ingredient_id": "red_onion", "status": "linked"}, {"item_n": 2, "ingredient_id": "chicken_breast", "status": "linked"}])}
    assert ("cooked", "red_onion") not in asked and ("cooked", "chicken_breast") in asked
    # the question never says what the recipe expects
    assert all("strips" not in c["question"] and "red" not in c["question"] for c in got.values())


def test_a_flag_needs_both_answers_against_the_recipe():
    c = {"flag_if": ["whole"]}
    assert read_look(c, "whole", "whole") == "differs"
    assert read_look(c, "whole", "cut") == "unclear" and read_look(c, "cut", "cant_tell") == "unclear"
    assert read_look(c, "cut", "cut") == "matches"


def test_the_look_check_flags_a_whole_carrot_and_a_whole_pepper(tmp_path):
    sheet, look, links = _case()
    answer = {"one whole, uncut piece", "red", "cooked: roasted, fried, baked or grilled"}
    pick = lambda names, labels: next((n for n in names if n in answer), "can't tell")
    inv, _ = make_inv(tmp_path, FakeVision(identity=pick), sheet=sheet, look=look)
    res = run_look_check(inv, sheet, look, links)
    flags = {f["flag_key"]: f for f in look_flags(res, sheet, "fixed")}
    assert set(flags) == {"looks:cut:carrot", "looks:cut:bell_pepper"}  # red pepper, cooked leg: as the recipe
    assert flags["looks:cut:carrot"]["status"] == "flag" and flags["looks:cut:carrot"]["severity"] == "medium"
    assert "cut into strips" in flags["looks:cut:carrot"]["edit_note"]
