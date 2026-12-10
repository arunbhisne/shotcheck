"""The local pages' data routes: answers and review decisions. Made-up data only."""

import json

from fastapi.testclient import TestClient
from test_run_fixed import FakeAll, make_test_set

from engine.api import create_app
from engine.config import Settings
from engine.fixed_path import run_fixed
from engine.llm import LLM


def client(tmp_path):
    s = Settings(project="t", location="global", private_dir=tmp_path, budget_usd=10.0,
                 model_vision="gemini-4-carbon", model_recipe="gemini-4-carbon", model_head_qa="gemini-4-hydrogen")
    ts = make_test_set(tmp_path)
    return s, ts, TestClient(create_app(s))


def test_answer_page_saves_ingredient_and_kind_and_keeps_first_time(tmp_path):
    s, ts, c = client(tmp_path)
    cases = c.get("/api/answer/cases").json()["cases"]
    assert {x["case_id"] for x in cases} == {"X01", "X02"}
    assert "recipe_text" in cases[0] and "flags" not in json.dumps(cases)  # no AI results on this page
    r = c.post("/api/answer/X01", json={"verdict": "doesnt_match", "seconds": 12.5,
                                         "problems": [{"ingredient": "Basilikum", "kind": "extra", "words": "on top"}]})
    assert r.json()["problems"][0]["ingredient_id"] == "basil"
    c.post("/api/answer/X01", json={"verdict": "doesnt_match", "seconds": 3, "problems": []})
    a = c.get("/api/answer/X01").json()
    assert a["seconds"] == 12.5 and a["edit_seconds"] == 3
    assert c.post("/api/answer/X01", json={"verdict": "maybe"}).status_code == 400
    assert c.post("/api/answer/NOPE", json={"verdict": "matches"}).status_code == 404


def test_review_reject_is_remembered_for_the_same_photo_and_recipe(tmp_path):
    s, ts, c = client(tmp_path)
    run_fixed(LLM(s, transport=FakeAll()), ts, "R-1", ["X01"], echo=lambda *_: None)
    items = c.get("/api/review/R-1/items").json()["items"]
    assert len(items) == 1 and items[0]["flag"]["ingredient_id"] == "basil"
    f = items[0]["flag"]
    assert c.post(f"/api/review/R-1/X01/{f['flag_id']}", json={"decision": "reject", "seconds": 4, "flag_key": f["flag_key"]}).json()["saved"]
    run_fixed(LLM(s, transport=FakeAll()), ts, "R-2", ["X01"], echo=lambda *_: None)
    assert c.get("/api/review/R-2/items").json()["items"] == []  # never shown again
    assert c.get("/photo/../../etc").status_code == 404


def _flag(key, status="flag", fid="F1", eids=()):
    kind, ing = key.split(":", 1)
    return {"flag_key": key, "flag_id": fid, "status": status, "kind": kind, "ingredient_id": ing, "ingredient": ing,
            "severity": "medium", "evidence_ids": list(eids), "sentence": "", "recipe_line": ""}


def test_real_flags_review_merges_both_paths_on_real_photos_only(tmp_path):
    """The reviewer checks each flag on the real photos once, whichever path raised it. Made-up data."""
    s, ts, c = client(tmp_path)
    from engine.core import CaseStore
    st = CaseStore(s.runs_dir, "R-9")
    real = {"case_id": "Y01", "photo": "photo_0001", "target_version": "XX-bowl-v1", "planted": False, "source": "inbox/01-XX-bowl"}
    st.save("Y01", "case.json", real)
    st.save("Y01", "status.json", {"status": "done"})
    st.save("Y01", "choice.json", {"chosen": "head_qa"})
    st.save("Y01", "flags.fixed.json", [_flag("extra:basil", eids=["E1"]), _flag("missing:rice", "unsure", "F2")])
    st.save("Y01", "flags.head_qa.json", [_flag("extra:basil", fid="F3"), _flag("missing:lime", fid="F1")])
    (st.case_dir("Y01") / "evidence").mkdir()
    st.save("Y01", "evidence/fixed.E1.json", {"crop_image": "evidence/fixed.E1.jpg"})
    st.save("Y01", "sheet.XX-bowl-v1.json", {"rows": [{"name_in_recipe": "Limette", "kind": "lime", "looks_like": "a green wedge",
                                                       "visible": "must_see", "ingredient_id": "lime", "source": "stated",
                                                       "quote": "Mit  Limette servieren."}]})
    rp = s.test_set_dir / "recipes" / "XX-bowl-v1.json"
    recipe = json.loads(rp.read_text(encoding="utf-8"))
    recipe.update(servings=2, steps=["Reis kochen.", "Mit Limette servieren, Basilikum nach Belieben."], step_titles=["Reis", "Anrichten"],
                  ingredients=[{"name": "Reis", "amount": 150, "unit": "g"}, {"name": "Limette", "amount": 1, "unit": "Stück"}],
                  pantry=["Salz"], page_url="https://example.com/recipe",
                  english_for_reviewer="Rice bowl\nCountry: X · Servings: 2\n\nIngredients (delivered in the box):\n- 150 g rice\n- 1 lime\n\n"
                                       "From your pantry (not delivered): salt\n\nSteps:\n1. Cook the rice.\n2. Serve with lime, basil if you like.\n")
    rp.write_text(json.dumps(recipe, ensure_ascii=False), encoding="utf-8")
    st.save("Y02", "case.json", {**real, "case_id": "Y02", "planted": True, "source": "plant:TC-B1:1"})
    st.save("Y02", "status.json", {"status": "done"})
    st.save("Y02", "flags.fixed.json", [_flag("extra:basil")])
    st.save("Y03", "case.json", {**real, "case_id": "Y03", "source": None})  # a known-answer case with no inbox source
    st.save("Y03", "status.json", {"status": "done"})
    st.save("Y03", "flags.fixed.json", [_flag("extra:basil")])

    d = c.get("/api/review/R-9/items?real_flags=1").json()
    items = d["items"]
    assert [(i["case_id"], i["key"]) for i in items] == [("Y01", "extra:basil"), ("Y01", "missing:lime")]  # no unsure, no planted
    basil, lime = items
    assert basil["raised_by"] == ["fixed", "head_qa"] and basil["crop"] == "evidence/fixed.E1.jpg"
    assert lime["raised_by"] == ["head_qa"]
    assert basil["recipe_rows"][0]["kind"] == "lime"
    # the website recipe, German beside English, so the reviewer can check the flag themselves
    r = lime["recipe"]
    assert r["title_en"] == "Rice bowl" and r["page_url"] == "https://example.com/recipe" and r["pantry_en"] == "salt"
    assert r["ingredients"][1] == {"de": "1 Stück Limette", "en": "1 lime"}
    assert r["steps"][1] == {"n": 2, "title": "Anrichten", "de": "Mit Limette servieren, Basilikum nach Belieben.",
                             "en": "Serve with lime, basil if you like."}
    # the citation: the recipe line that made ShotCheck expect the food
    assert lime["citation"] == {"quote": "Mit  Limette servieren.", "step_n": 2, "source": "stated", "name_in_recipe": "Limette"}
    assert lime["mentions"] == [2] and basil["citation"] is None and basil["mentions"] == [2]  # "basil" is in step 2
    note = "The basil is there, top left, under the lime. " * 20
    assert c.post("/api/review/R-9/Y01/extra%3Abasil", json={"decision": "reject", "seconds": 7, "flag_key": "extra:basil",
                                                               "note": note}).json()["saved"]
    again = c.get("/api/review/R-9/items?real_flags=1").json()["items"]
    assert again[0]["decision"]["decision"] == "reject" and again[1]["decision"] is None
    assert again[0]["decision"]["note"] == note.strip()  # long notes are kept whole
    assert len(c.get("/api/review/R-9/items").json()["items"]) == 4  # the normal page is unchanged


def test_a_flag_seen_in_two_spots_shows_the_close_up_at_its_own_pin(tmp_path):
    """One flag per food can stand for two spots; its box is the first spot's, so its close-up must be too.
    Before the fix the page showed the last close-up, the other spot (L001 sesame and carrot). Made-up data."""
    s, ts, c = client(tmp_path)
    from engine.core import CaseStore
    st = CaseStore(s.runs_dir, "R-8")
    st.save("Y01", "case.json", {"case_id": "Y01", "photo": "photo_0001", "target_version": "XX-bowl-v1", "planted": False})
    st.save("Y01", "status.json", {"status": "done"})
    st.save("Y01", "flags.fixed.json", [{**_flag("extra:basil", eids=["E1", "E2"]), "box": [100, 100, 200, 200]},
                                        {**_flag("missing:lime", fid="F2", eids=["E3"]), "box": None}])
    (st.case_dir("Y01") / "evidence").mkdir()
    st.save("Y01", "evidence/fixed.E1.json", {"box": [100, 100, 200, 200], "crop_image": "evidence/crop_spot_one.jpg"})
    st.save("Y01", "evidence/fixed.E2.json", {"box": [600, 600, 900, 900], "crop_image": "evidence/crop_spot_two.jpg"})
    st.save("Y01", "evidence/fixed.E3.json", {"box": [0, 0, 1000, 1000], "crop_image": "evidence/crop_whole.jpg"})
    crops = {i["flag"]["flag_id"]: i["crop"] for i in c.get("/api/review/R-8/items").json()["items"]}
    assert crops == {"F1": "evidence/crop_spot_one.jpg", "F2": "evidence/crop_whole.jpg"}


def test_answers_saved_at_the_same_moment_are_all_kept(tmp_path):
    """Each save reads the review file, adds one answer and writes it back; two at once used to drop one."""
    from concurrent.futures import ThreadPoolExecutor

    from engine.core import CaseStore
    s, ts, c = client(tmp_path)
    st = CaseStore(s.runs_dir, "R-7")
    st.save("Y01", "case.json", {"case_id": "Y01", "photo": "photo_0001", "target_version": "XX-bowl-v1"})
    post = lambda i: c.post(f"/api/review/R-7/Y01/F{i}", json={"decision": "reject" if i % 2 else "approve", "flag_key": f"extra:f{i}"})
    with ThreadPoolExecutor(16) as pool:
        assert all(r.status_code == 200 for r in pool.map(post, range(30)))
    saved = json.loads((s.runs_dir / "R-7" / "review.json").read_text())["decisions"]
    rejected = json.loads((s.private_dir / "review" / "rejected.json").read_text())["rejected"]
    assert len(saved) == 30 and len(rejected) == 15


def test_a_save_with_a_bad_seconds_value_is_still_saved(tmp_path):
    s, ts, c = client(tmp_path)
    assert c.post("/api/answer/X01", json={"verdict": "matches", "seconds": None}).json()["saved"]
    assert c.post("/api/answer/X01", json={"verdict": "matches", "seconds": "abc"}).json()["saved"]
