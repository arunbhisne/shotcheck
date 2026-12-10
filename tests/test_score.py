"""The scorer: a flag on the wrong ingredient is not a catch. Made-up data."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))

from score import fmt, score, wilson  # noqa: E402
from test_run_fixed import FakeAll, make_test_set  # noqa: E402

from engine.config import Settings  # noqa: E402
from engine.fixed_path import run_fixed  # noqa: E402
from engine.llm import LLM  # noqa: E402


def setup(tmp_path, answers):
    s = Settings(project="t", location="global", private_dir=tmp_path, budget_usd=10.0,
                 model_vision="gemini-4-carbon", model_recipe="gemini-4-carbon", model_head_qa="gemini-4-hydrogen")
    ts = make_test_set(tmp_path)
    run_fixed(LLM(s, transport=FakeAll()), ts, "S-1", echo=lambda *_: None)
    (tmp_path / "test-set" / "answers").mkdir()
    (tmp_path / "test-set" / "answers" / "answers.json").write_text(json.dumps({"answers": answers}))
    return s


def ans(verdict, probs=(), secs=20):
    return {"verdict": verdict, "seconds": secs,
            "problems": [{"ingredient_text": i, "ingredient_id": i, "kind": k} for i, k in probs]}


def test_right_ingredient_is_a_catch_and_correct_photo_is_no_false_alarm(tmp_path):
    s = setup(tmp_path, {"X01": ans("doesnt_match", [("basil", "extra")]), "X02": ans("matches")})
    o = score("S-1", "fixed", s)
    assert (o["catch_rate"]["k"], o["catch_rate"]["n"]) == (1, 1)
    assert (o["false_alarm_photos"]["k"], o["false_alarm_photos"]["n"]) == (0, 1)
    assert o["by_hand_seconds_per_photo"] == 20


def test_wrong_ingredient_flag_is_not_a_catch(tmp_path):
    s = setup(tmp_path, {"X01": ans("doesnt_match", [("parsley", "extra")]), "X02": ans("matches")})
    o = score("S-1", "fixed", s)
    assert o["catch_rate"]["k"] == 0 and o["wrong_flags"]["k"] == 1
    assert {f["kind"] for f in o["failures"]} == {"missed", "false alarm"}


def test_wilson_range():
    lo, hi = wilson(5, 5)
    assert 0.5 < lo < 0.6 and hi == 1.0
    assert fmt(0, 0) == "0 of 0"
