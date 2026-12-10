"""The recipe-file audit (eval/recipe_audit.py). Made-up recipes, code only."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
from recipe_audit import audit_recipe, same_word  # noqa: E402

from engine.core import word_lists  # noqa: E402


def recipe(**kw):
    base = {"version_id": "XX-01-made-up", "title": "Made-up Lentil Bowl", "page_url": "",
            "ingredients": [{"name": "braune Linsen"}, {"name": "rote Zwiebel"}, {"name": "Ofenkartoffel"},
                            {"name": "Bio Hähnchenbruststreifen"}, {"name": "saure Sahne"}],
            "pantry": ["Salz", "Öl", "Pfeffer"],
            "steps": ["Linsen kochen. Zwiebel würfeln. Kartoffeln in Spalten schneiden.",
                      "Hähnchen anbraten und salzen*.",
                      "Alles anrichten und saure Sahne darauf geben."]}
    base.update(kw)
    return base


def kinds(findings):
    return sorted((f.kind, f.food) for f in findings)


def test_a_consistent_recipe_has_no_findings():
    # compounds both ways ("Kartoffeln" for "Ofenkartoffel"), a generic word ("Hähnchen"), part of a name ("Zwiebel")
    assert audit_recipe(recipe(), word_lists()) == []


def test_named_differently_and_not_in_the_box_and_a_plating_step():
    r = recipe(steps=["Linsen kochen. Schalotte würfeln. Kartoffeln schneiden.", "Hähnchen anbraten.",
                      "Anrichten, saure Sahne darauf geben und mit Petersilie bestreuen."])
    f = audit_recipe(r, word_lists())
    assert ("named_differently", "shallot") in kinds(f)  # the box says red onion
    parsley = next(x for x in f if x.food == "parsley")
    assert parsley.kind == "step_food_not_in_box" and parsley.plating_step


def test_a_look_alike_on_the_card_is_a_slip_even_if_a_photo_cant_tell():
    r = recipe(steps=recipe()["steps"][:2] + ["Alles anrichten und Joghurt darauf geben."])
    f = audit_recipe(r, word_lists())
    assert ("named_differently", "yoghurt") in kinds(f) and ("unused_box_food", "saure Sahne") in kinds(f)


def test_titles_and_page_addresses_that_promise_another_food():
    r = recipe(title="Hähnchen-Linsen-Bowl mit Brokkoli", page_url="https://example.test/recipes/linsen-bowl-mit-lachs-0123456789abcdef")
    f = kinds(audit_recipe(r, word_lists()))
    assert ("name_promises_food", "broccoli") in f and ("name_promises_food", "salmon") in f
    assert not any(food == "poultry" for _, food in f)  # the box has chicken (inside a compound name)
    r2 = recipe(ingredients=[i for i in recipe()["ingredients"] if "Hähnchen" not in i["name"]],
                steps=recipe()["steps"][:1] + recipe()["steps"][2:], title="Hähnchensalat mit Linsen")
    assert ("name_promises_food", "poultry") in kinds(audit_recipe(r2, word_lists()))


def test_amounts_unit_change_and_small_packs():
    ings = [{"name": "Frühlingszwiebel", "amounts_by_servings": {"2": "2", "3": "3", "4": "120 g"}},
            {"name": "Koriander", "amounts_by_servings": {"2": "10 g", "3": "10 g", "4": "10 g"}},  # a fixed herb pack: fine
            {"name": "Linsen", "amounts_by_servings": {"2": "200 g", "3": "150 g", "4": "400 g"}}]
    r = recipe(ingredients=ings, steps=["Frühlingszwiebel, Koriander und Linsen verwenden."] * 3)
    f = [x for x in audit_recipe(r, word_lists()) if x.kind == "amounts_dont_scale"]
    assert sorted(x.food for x in f) == ["Frühlingszwiebel", "Linsen"]


def test_same_word_rules():
    assert same_word("kartoffelpuree", "ofenkartoffel") and same_word("feta", "fetakase")
    assert same_word("huhnerbruhe", "bruhepulver")  # a compound's head and another's first part
    assert not same_word("schalotte", "zwiebel") and not same_word("ofen", "ofenkartoffel")
