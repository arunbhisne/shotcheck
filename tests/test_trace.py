"""The trace: every step, AI call, check and decision in one timeline per case, and each flag followed back to
the AI answers it stands on. Every recipe and photo here is made-up."""
import json

from test_head_qa_tools import setup
from test_run_fixed import FakeAll, make_test_set, run_fixed, settings

from engine.llm import LLM
from engine.trace import explain, run_index, timeline


def test_a_case_leaves_one_timeline_with_every_step_in_order(tmp_path):
    ts = make_test_set(tmp_path)
    run_fixed(LLM(settings(tmp_path), transport=FakeAll()), ts, "T-1", echo=lambda *_: None)
    case = tmp_path / "runs" / "T-1" / "X01"
    ev = timeline(case)
    steps = [e["step"] for e in ev]
    for s in ("recipe", "photo", "ai_call", "link", "watch", "check", "verdict", "flag", "choice", "status"):
        assert s in steps, s
    assert [e["n"] for e in ev] == list(range(1, len(ev) + 1))  # numbered, oldest first
    assert steps.index("photo") < steps.index("link") < steps.index("check") < steps.index("verdict") < steps.index("flag")
    # every AI call names the file that holds its question and answer
    for e in (x for x in ev if x["step"] == "ai_call"):
        assert (case / e["refs"]["raw_file"]).exists()
    # a check names the AI calls it stands on, and they are in the timeline
    check = next(e for e in ev if e["step"] == "check")
    called = {e["refs"].get("call_id") for e in ev if e["step"] == "ai_call"}
    assert check["refs"]["call_ids"] and set(check["refs"]["call_ids"]) <= called


def test_a_flag_is_followed_back_to_the_ai_answers(tmp_path):
    ts = make_test_set(tmp_path)
    run_fixed(LLM(settings(tmp_path), transport=FakeAll()), ts, "T-1", echo=lambda *_: None)
    case = tmp_path / "runs" / "T-1" / "X01"
    flag = json.loads((case / "flags.fixed.json").read_text())[0]
    x = explain(case, flag["flag_id"])
    assert x["flag"]["flag_key"] == flag["flag_key"] and x["verdicts"][0]["decided_by"] == "rules"
    calls = [c for ch in x["checks"] for c in ch["ai_calls"]]
    assert calls and all(c["raw_file"] and (case / c["raw_file"]).exists() for c in calls)
    assert "error" in explain(case, "F99")


def test_the_ai_managers_calls_and_reasons_are_in_the_timeline(tmp_path):
    sess, llm, store, fake = setup(tmp_path)
    sess.brief()
    sess.call("zoom_check", {"watch_id": "W1", "region": "item:3", "reason": "Is item 3 basil?"})
    ev = timeline(store.run_dir / "X01")
    m = [e for e in ev if e["step"] == "manager"]
    assert m[-1]["why"] == "Is item 3 basil?" and m[-1]["refs"]["evidence_id"] == "E1"
    # the Head QA saves its watch list after every call; each watched item is in the timeline once
    watched = [e["refs"]["watch_id"] for e in ev if e["step"] == "watch" and e["refs"].get("path") == "head_qa"]
    assert len(watched) == len(set(watched))


def test_a_run_index_lists_every_decision_across_cases(tmp_path):
    ts = make_test_set(tmp_path)
    run_fixed(LLM(settings(tmp_path), transport=FakeAll()), ts, "T-1", echo=lambda *_: None)
    out = run_index(tmp_path / "runs" / "T-1")
    rows = [json.loads(l) for l in out.read_text().splitlines()]
    assert {r["case_id"] for r in rows} == {"X01", "X02"} and "ai_call" not in {r["step"] for r in rows}
    assert any(r["step"] == "flag" and r["case_id"] == "X01" for r in rows)


def test_a_half_written_last_event_is_left_for_the_next_read(tmp_path):
    """The progress page reads the trace while events are appended; a line without its newline isn't complete yet."""
    from engine.trace import timeline
    (tmp_path / "trace.jsonl").write_text('{"n": 1, "step": "recipe"}\n{"n": 2, "step": "pho', encoding="utf-8")
    assert [e["n"] for e in timeline(tmp_path)] == [1]
