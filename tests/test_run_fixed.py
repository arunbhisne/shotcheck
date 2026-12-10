"""End to end on a made-up case, with a fake Gemini: sheets, blind look, compare, zoom, flags, case file."""

import json

from PIL import Image as PILImage

from engine.config import Settings
from engine.core import TestSet
from engine.fixed_path import run_fixed
from engine.llm import LLM, Budget


def plate_map(foods):
    """A made-up Recipe Reader answer: one plate, and one component per (id, recipe line, visible, main)."""
    comps, ings = [], []
    for n, (iid, name, visible, main) in enumerate(foods, 1):
        comps.append({"id": f"K{n}", "name": name, "food_id": iid, "vessel": "V1", "where": "not_stated", "form": "not_stated",
                      "cooked": "not_stated", "arrangement": "not_stated", "pieces_total": 0, "looks_like": f"{name}, made-up.",
                      "confusable_with": [], "visible": visible, "main": main, "source": "not_stated", "quote": ""})
        ings.append({"name_in_recipe": name, "ingredient_id": iid, "alternative_group": "",
                     "parts": [{"part": "all", "goes_to": f"K{n}", "quote": ""}]})
    return {"servings": 2, "vessels": [{"id": "V1", "kind": "bowl", "holds": "the bowl", "quote": ""}], "components": comps, "ingredients": ings}


class FakeAll:
    def __init__(self):
        self.calls = []

    def send(self, req, extra_text=None):
        self.calls.append(req.purpose)
        usage = {"prompt_token_count": 3000, "candidates_token_count": 300, "thoughts_token_count": 200}
        text = "\n".join(p for p in req.parts if isinstance(p, str))
        if req.purpose == "journey_sheet":
            foods = [("carrot", "Carrot", "must_see", True), ("lentils", "Lentils", "must_see", True)]
            if "- Basil" in text:
                foods.append(("basil", "Basil", "must_see", False))
            return json.dumps(plate_map(foods)), usage
        if req.purpose == "blind_look":
            assert "carrot" not in text.lower()  # no ingredient list reaches the photo step

            def it(desc, name, family, box):
                return {"box": box, "vessel": 1, "where": "mixed_in", "description": desc, "family": family,
                        "unclear_because": "clear", "name": name, "could_also_be": []}
            return json.dumps({"vessels": [{"n": 1, "kind": "bowl", "box": [100, 50, 950, 950]}], "packaging_visible": False, "props": [],
                               "items": [it("orange halves, 4, roasted", "carrot", "root_veg", [300, 100, 700, 500]),
                                         it("brown small round, many, cooked", "lentils", "legume", [200, 100, 900, 900]),
                                         it("green small leaves, a few, raw", "small green leafy herb", "leafy_herb", [150, 600, 260, 720])]}), usage
        if req.purpose == "link_items":
            # a Matcher that follows the photo step's names; the herb is the recipe's basil when the recipe has basil
            has_basil = "\nbasil | " in text
            links = [{"item_n": 1, "reason": "named carrot", "link": "same_food", "ingredient_id": "carrot"},
                     {"item_n": 2, "reason": "named lentils", "link": "same_food", "ingredient_id": "lentils"},
                     {"item_n": 3, "reason": "a green herb", "link": "same_food" if has_basil else "none", "ingredient_id": "basil" if has_basil else ""}]
            return json.dumps({"items": links}), usage
        if req.purpose == "zoom_ask":
            import re
            opts = {k: re.sub(r" \(.*\)$", "", v) for k, v in re.findall(r"\((\w)\) (.+)", text)}
            letter = next(k for k, v in opts.items() if v == "basil")
            return json.dumps({"choice": letter, "what_i_see": "basil leaves"}), usage
        if req.purpose == "zoom_decoy":
            return json.dumps({"answers": {l[2:]: "no" for l in text.splitlines()}}), usage
        if req.purpose == "zoom_presence":
            import re
            return json.dumps({"answers": {k: "no" for k in re.findall(r"^\((\w)\) ", text, re.M)}}), usage
        raise AssertionError(req.purpose)


def make_test_set(tmp_path):
    ts = tmp_path / "test-set"
    (ts / "recipes").mkdir(parents=True)
    (ts / "photos").mkdir()
    base = {"country": "XX", "servings": 2, "steps": ["Roast the carrots.", "Simmer the lentils."]}
    old = dict(base, title="Bowl v1 (made-up)", ingredients=[{"name": "Carrot"}, {"name": "Lentils"}, {"name": "Basil"}])
    new = dict(base, title="Bowl v2 (made-up)", ingredients=[{"name": "Carrot"}, {"name": "Lentils"}])
    (ts / "recipes" / "XX-bowl-v1.json").write_text(json.dumps(old))
    (ts / "recipes" / "XX-bowl-v2.json").write_text(json.dumps(new))
    im = PILImage.new("RGB", (800, 600))
    im.putdata([((x * 3) % 256, (y * 7) % 256, 90) for y in range(600) for x in range(800)])
    im.save(ts / "photos" / "photo_0001.jpg")
    (ts / "photos" / "photo_0001.paperwork.json").write_text(json.dumps({"original_name": "made-up.jpg"}))
    (ts / "cases.json").write_text(json.dumps({"cases": [
        {"case_id": "X01", "photo": "photo_0001", "target_version": "XX-bowl-v2", "compare_versions": ["XX-bowl-v1"],
         "trigger": "recipe_changed", "planted": True},
        {"case_id": "X02", "photo": "photo_0001", "target_version": "XX-bowl-v1", "compare_versions": [],
         "trigger": "new_photo", "planted": True},
    ]}))
    return TestSet(ts)


def settings(tmp_path, budget=10.0):
    return Settings(project="t", location="global", private_dir=tmp_path, budget_usd=budget,
                    model_vision="gemini-4-carbon", model_recipe="gemini-4-carbon", model_head_qa="gemini-4-hydrogen")


def test_run_fixed_end_to_end(tmp_path):
    ts = make_test_set(tmp_path)
    fake = FakeAll()
    llm = LLM(settings(tmp_path), transport=fake)
    summary = run_fixed(llm, ts, "T-1", echo=lambda *_: None)
    by = {c["case_id"]: c for c in summary["cases"]}
    assert by["X01"]["status"] == "done" and by["X01"]["flags"] == 1
    assert by["X02"]["status"] == "done" and by["X02"]["flags"] == 0
    flags = json.loads((tmp_path / "runs" / "T-1" / "X01" / "flags.fixed.json").read_text())
    assert [(f["ingredient_id"], f["kind"], f["severity"]) for f in flags] == [("basil", "extra", "medium")]
    md = (tmp_path / "runs" / "T-1" / "X01" / "case_file.md").read_text()
    assert "Remove the basil" in md
    # the photo looker never saw the recipe (the recipe wall)
    raws = [json.loads(p.read_text()) for p in (tmp_path / "runs" / "T-1" / "X01" / "llm_raw").glob("*.json")]
    look = [r for r in raws if r.get("purpose") == "blind_look" and not r.get("cache_hit")]
    assert look and all("Carrot" not in json.dumps(r["parts"]) and "made-up.jpg" not in json.dumps(r["parts"]) for r in look)
    # the second case reuses the cached blind look and the cached v1 sheet; each case links once
    assert fake.calls.count("blind_look") == 1 and fake.calls.count("journey_sheet") == 2 and fake.calls.count("link_items") == 2


def test_money_stop_marks_cases_not_run(tmp_path):
    ts = make_test_set(tmp_path)
    llm = LLM(settings(tmp_path, budget=0.10), transport=FakeAll())
    summary = run_fixed(llm, ts, "T-2", echo=lambda *_: None)
    assert summary["money_stop"] and all(c["status"] == "not_run" for c in summary["cases"])


def test_core_failure_is_couldnt_check_never_pass(tmp_path):
    ts = make_test_set(tmp_path)

    class Broken(FakeAll):
        def send(self, req, extra_text=None):
            if req.purpose == "blind_look":
                return "not json", {"prompt_token_count": 10, "candidates_token_count": 1}
            return super().send(req, extra_text)

    llm = LLM(settings(tmp_path), transport=Broken())
    summary = run_fixed(llm, ts, "T-3", ["X02"], echo=lambda *_: None)
    assert summary["cases"][0]["status"] == "couldnt_check"


# ---- recipes read ahead of time, and all missing versions at once

import threading  # noqa: E402
import time  # noqa: E402

from engine.core import CaseStore  # noqa: E402
from engine.fixed_path import step_sheets  # noqa: E402


class SlowSheets(FakeAll):
    """Each recipe read takes 0.3 s and records how many run at the same time."""

    def __init__(self):
        super().__init__()
        self.now, self.peak, self.lock = 0, 0, threading.Lock()

    def send(self, req, extra_text=None):
        if req.purpose == "journey_sheet":
            with self.lock:
                self.now += 1
                self.peak = max(self.peak, self.now)
            time.sleep(0.3)
            with self.lock:
                self.now -= 1
        return super().send(req, extra_text)


def test_missing_sheets_are_read_at_the_same_time_then_come_from_the_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("SHOTCHECK_MAX_CONCURRENT", "4")
    ts = make_test_set(tmp_path)
    fake = SlowSheets()
    llm = LLM(settings(tmp_path), transport=fake)
    case = ts.case("X01")  # target v2 plus v1 to compare
    sheets = step_sheets(llm, ts, case, CaseStore(tmp_path / "runs", "T-4"))
    assert set(sheets) == {"XX-bowl-v2", "XX-bowl-v1"} and fake.peak == 2
    step_sheets(llm, ts, case, CaseStore(tmp_path / "runs", "T-5"))  # sheets exist: no new recipe call
    assert fake.calls.count("journey_sheet") == 2


def test_one_failed_recipe_version_makes_the_case_couldnt_check(tmp_path):
    ts = make_test_set(tmp_path)

    class OneBad(FakeAll):
        def send(self, req, extra_text=None):
            if req.purpose == "journey_sheet" and "- Basil" in "\n".join(p for p in req.parts if isinstance(p, str)):
                return "not json", {"prompt_token_count": 10, "candidates_token_count": 1}
            return super().send(req, extra_text)

    llm = LLM(settings(tmp_path), transport=OneBad())
    summary = run_fixed(llm, ts, "T-6", ["X01"], echo=lambda *_: None)
    assert summary["cases"][0]["status"] == "couldnt_check" and "XX-bowl-v1" in summary["cases"][0]["why"]


def test_read_recipes_command_saves_every_version_and_a_repeat_skips_the_cache(tmp_path, monkeypatch):
    from engine import __main__ as cli

    ts = make_test_set(tmp_path)
    fake = FakeAll()
    monkeypatch.setattr(cli, "load_settings", lambda: settings(tmp_path))
    monkeypatch.setattr(cli, "LLM", lambda s: LLM(s, transport=fake))
    monkeypatch.setattr("engine.core.TestSet", lambda root: ts)
    assert cli.main(["read-recipes", "--thinking", "low", "--repeat", "2", "--label", "t"]) == 0
    saved = sorted(p.relative_to(tmp_path / "sheets" / "t").as_posix() for p in (tmp_path / "sheets" / "t").rglob("*.json"))
    assert saved == ["run1/XX-bowl-v1.json", "run1/XX-bowl-v2.json", "run2/XX-bowl-v1.json", "run2/XX-bowl-v2.json"]
    assert fake.calls.count("journey_sheet") == 4  # the repeat asked again instead of reusing the cache
