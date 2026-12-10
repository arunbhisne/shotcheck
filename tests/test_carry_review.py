"""Carrying a reviewer's answers to a new run (eval/carry_review.py). Made-up data."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
from carry_review import carry, compare  # noqa: E402


def flags(*keys):
    return [{"flag_key": k, "status": "flag"} for k in keys] + [{"flag_key": "extra:maybe", "status": "unsure"}]


def test_a_removed_false_alarm_and_a_new_flag_are_told_apart(tmp_path):
    old, new = tmp_path / "OLD", tmp_path / "NEW"
    (old / "C01").mkdir(parents=True)
    (old / "review.json").write_text(json.dumps({"decisions": {
        "C01/extra:pineapple": {"decision": "reject", "note": "fried potato"},
        "C01/missing:lemon": {"decision": "approve", "note": "no lemon"}}}))
    for path in ("fixed", "head_qa"):
        (new / "C01").mkdir(parents=True, exist_ok=True)
        (new / "C01" / f"flags.{path}.json").write_text(json.dumps(flags("missing:lemon", "extra:basil")))
    out = compare(tmp_path, "OLD", "NEW")
    assert out["paths"]["head_qa"] == {"reject gone": 1, "approve kept": 1}
    assert out["new_flags"]["fixed"] == ["C01/extra:basil"]  # the unsure flag is not a new flag
    assert carry(tmp_path, "OLD", "NEW") == 1
    carried = json.loads((new / "review.json").read_text())["decisions"]
    assert list(carried) == ["C01/missing:lemon"] and carried["C01/missing:lemon"]["carried_from"] == "OLD"


def test_a_case_the_new_run_never_ran_is_not_counted_as_gone(tmp_path):
    (tmp_path / "OLD").mkdir()
    (tmp_path / "OLD" / "review.json").write_text(json.dumps({"decisions": {"C02/extra:x": {"decision": "reject", "note": ""}}}))
    (tmp_path / "NEW").mkdir()
    out = compare(tmp_path, "OLD", "NEW")
    assert out["paths"]["fixed"] == {"not run": 1} and out["not_run"] == ["C02"]
