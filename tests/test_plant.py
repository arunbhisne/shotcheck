"""Planted cases (eval/plant.py): recipe-copy edits and scoring against a base case. Made-up data."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
from plant import edit, score_case  # noqa: E402

from engine.core import CaseStore, TestSet  # noqa: E402

RECIPE = {"version_id": "XX-01-bowl", "title": "Lachs-Bowl mit Kresse", "country": "XX", "servings": 2,
          "ingredients": [{"name": "Lachsfilet"}, {"name": "grüne Kresse"}, {"name": "Reis"}], "pantry": ["Salz"],
          "steps": ["Reis kochen. Kresse abschneiden.", "Lachs braten. Mit Kresse toppen. Guten Appetit!"],
          "english_for_reviewer": "made-up"}


def test_edit_changes_a_copy_only():
    r = edit(RECIPE, drop=["grüne Kresse"], step_sub=[(r"Kresse abschneiden\.\s*", ""), (r" Mit Kresse toppen\.", "")],
             title_sub=[(r" mit Kresse", "")], add=[{"name": "Schnittlauch"}], step_add="Mit Schnittlauch bestreuen.",
             optional=["Schnittlauch"])
    assert "Kresse" not in json.dumps({k: r[k] for k in ("title", "ingredients", "steps")}, ensure_ascii=False)
    assert r["steps"][-1].endswith("Mit Schnittlauch bestreuen. Guten Appetit!") and r["ingredients"][-1]["optional"]
    assert "english_for_reviewer" not in r and RECIPE["ingredients"][1]["name"] == "grüne Kresse"  # the real recipe is untouched
    swapped = edit(RECIPE, rename={"Lachsfilet": "Hähnchenbrustfilet", "Lachs": "Hähnchen"})
    assert swapped["title"].startswith("Hähnchen-Bowl") and swapped["ingredients"][0]["name"] == "Hähnchenbrustfilet"


def flag(kind, iid, sev="low", status="flag"):
    return {"flag_key": f"{kind}:{iid}", "status": status, "kind": kind, "ingredient_id": iid, "ingredient": iid, "severity": sev}


def test_score_counts_only_the_planted_change(tmp_path):
    root = tmp_path / "test-set"
    (root / "recipes").mkdir(parents=True)
    (root / "cases.json").write_text(json.dumps({"cases": [{"case_id": "C02", "photo": "p", "target_version": "XX-01-bowl"}]}))
    (root / "recipes" / "XX-01-bowl.json").write_text(json.dumps(RECIPE))
    store = CaseStore(tmp_path / "runs", "R")
    store.save("C01", "flags.fixed.json", [flag("missing", "lime", "medium")])  # the real base case's own flag
    store.save("C02", "status.json", {"status": "done"})
    store.save("C02", "flags.fixed.json", [flag("missing", "lime", "medium"), flag("extra", "cress", "low"), flag("extra", "parsley", "low")])
    exp = {"tc": "TC-B1", "what": "cress taken off", "base_case": "C01",
           "expect": [{"food": "cress", "kind": "extra", "want": "flag", "severity": "low"}]}
    r = score_case(TestSet(root), store, store, "C02", exp, "fixed")
    assert r["results"][0]["ok"] and r["side_effects"] == ["extra:parsley"] and not r["passed"]  # parsley is new: a side effect
    exp["expect"][0]["severity"] = "medium"
    assert not score_case(TestSet(root), store, store, "C02", exp, "fixed")["results"][0]["ok"]  # right food, wrong severity
    exp2 = {"tc": "TC-B7", "what": "optional chives", "base_case": "C01",
            "expect": [{"food": "chives", "kind": "missing", "want": "no_flag"}]}
    store.save("C02", "flags.fixed.json", [flag("missing", "lime", "medium"), flag("missing", "chives", "medium", status="unsure")])
    r2 = score_case(TestSet(root), store, store, "C02", exp2, "fixed")
    assert r2["passed"] and "unsure" in r2["results"][0]["got"]
    store.save("C03", "flags.fixed.json", [])  # never ran: no status.json
    r3 = score_case(TestSet(root), store, store, "C03", exp2, "fixed")
    assert not r3["passed"] and "not run" in r3["results"][0]["got"]
    # a case the Head QA never ran has no flags.head_qa.json; that is "not run on this path", not "no flag"
    store.save("C04", "status.json", {"status": "done"})
    store.save("C04", "flags.fixed.json", [flag("extra", "cress", "low")])
    r4 = score_case(TestSet(root), store, store, "C04", exp2, "head_qa")
    assert not r4["passed"] and "no head_qa result" in r4["results"][0]["got"]
    # a base case with no result on the path: its side-effect check can't run, so the case can't pass yet
    store.save("C05", "status.json", {"status": "done"})
    store.save("C05", "flags.head_qa.json", [])
    exp3 = dict(exp2, base_case="C06")
    r5 = score_case(TestSet(root), store, store, "C05", exp3, "head_qa")
    assert not r5["passed"] and any("base case C06" in x["got"] for x in r5["results"])


def test_variant_cross_case_counts_the_expected_food_as_a_difference(tmp_path):
    # a variant cross: the bowl photo with chicken against the same bowl's recipe without it. The flag may name another
    # chicken cut than the recipe's; that is the expected food, not a stray flag on a food both recipes share
    root = tmp_path / "test-set"
    (root / "recipes").mkdir(parents=True)
    with_chicken = dict(RECIPE, version_id="XX-02-bowl-extra", ingredients=RECIPE["ingredients"] + [{"name": "Hähnchenbrustfilet"}])
    (root / "recipes" / "XX-01-bowl.json").write_text(json.dumps(RECIPE))
    (root / "recipes" / "XX-02-bowl-extra.json").write_text(json.dumps(with_chicken))
    (root / "cases.json").write_text(json.dumps({"cases": [{"case_id": "C09", "photo": "p", "target_version": "XX-01-bowl"}]}))
    store = CaseStore(tmp_path / "runs", "R")
    store.save("C08", "flags.fixed.json", [])
    store.save("C09", "status.json", {"status": "done"})
    store.save("C09", "flags.fixed.json", [flag("extra", "chicken_pieces", "high")])
    exp = {"tc": "TC-A5", "what": "variants", "base_case": "C08", "diff_with": "XX-02-bowl-extra",
           "expect": [{"food": "chicken_breast", "also": ["chicken_pieces"], "kind": "extra", "want": "flag", "severity": "high"},
                      {"want": "only_differing_foods"}]}
    r = score_case(TestSet(root), store, store, "C09", exp, "fixed")
    assert r["passed"], r


def test_an_edited_photo_becomes_a_case_against_the_real_recipe(tmp_path):
    # a photo edited outside (an image AI) is checked against the real recipe. The AI steps must see
    # nothing but a neutral photo the size of the real one, with the real photo's paperwork; the base case is the real photo's
    from PIL import Image

    import plant as plant_mod

    root = tmp_path / "test-set"
    (root / "recipes").mkdir(parents=True)
    (root / "photos").mkdir()
    (root / "inbox").mkdir()
    (root / "recipes" / "XX-01-bowl.json").write_text(json.dumps(RECIPE))
    Image.new("RGB", (300, 200), "white").save(root / "photos" / "photo_0001.jpg")
    (root / "photos" / "photo_0001.paperwork.json").write_text(json.dumps({"original_name": "dish-main.jpg", "country": "XX"}))
    (root / "photos" / "index.json").write_text(json.dumps({"01-XX-bowl__dish-main.jpg": {"photo_id": "photo_0001", "raw_file": "01-XX-bowl",
                                                                                          "width": 300, "height": 200}}))
    Image.new("RGB", (600, 400), "orange").save(root / "inbox" / "01-XX-bowl__carrots.png")
    (root / "cases.json").write_text(json.dumps({"cases": [{"case_id": "C01", "photo": "photo_0001", "target_version": "XX-01-bowl",
                                                           "test_group": "TC-A1", "source": "inbox/01-XX-bowl"}]}))

    class Catalogue:
        BASE = {"01": ("XX-01-bowl", "photo_0001")}
        MUST_BE_GONE = {}

        @staticmethod
        def catalogue(ts):
            return [{"tc": "TC-E1", "base": "01", "what": "carrots added (made-up)", "recipe": None,
                     "photo_file": "inbox/01-XX-bowl__carrots.png",
                     "expect": [{"food": "carrot", "kind": "extra", "want": "flag"}]}]

    orig = plant_mod.load_catalogue
    plant_mod.load_catalogue = lambda r: Catalogue
    try:
        added = plant_mod.plant(root, log=lambda *_: None)
        assert plant_mod.plant(root, log=lambda *_: None) == []  # a rerun adds nothing and keeps the same photo
    finally:
        plant_mod.load_catalogue = orig
    case = json.loads((root / "cases.json").read_text())["cases"][-1]
    assert added == ["C02"] and case["target_version"] == "XX-01-bowl" and case["photo"] == "photo_0002"
    with Image.open(root / "photos" / "photo_0002.jpg") as im:
        assert im.size == (300, 200)
    assert json.loads((root / "photos" / "photo_0002.paperwork.json").read_text()) == {"original_name": "dish-main.jpg", "country": "XX"}
    assert json.loads((root / "planted.json").read_text())["C02"]["base_case"] == "C01"
