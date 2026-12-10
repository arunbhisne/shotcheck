"""The Head QA's 8 tools, start_case first, its budget and the verdict check. Fake model, made-up case."""

import json
import time

import pytest

from engine.config import Settings
from engine.core import CaseStore
from engine.head_qa_tools import BUDGET, BUDGET_CAP, SECONDS_NEEDED, SUBMIT_RESERVE, TOOL_NAMES, TOOL_SCHEMAS, HeadQASession, budget_for
from engine.questions import WatchItem
from engine.llm import LLM
from test_run_fixed import FakeAll, make_test_set


def setup(tmp_path, budget=10.0, case="X01", mode=None, start=True):
    s = Settings(project="t", location="global", private_dir=tmp_path, budget_usd=budget,
                 model_vision="gemini-4-carbon", model_recipe="gemini-4-carbon", model_head_qa="gemini-4-hydrogen")
    ts = make_test_set(tmp_path)
    fake = FakeAll()
    llm = LLM(s, transport=fake)
    store = CaseStore(s.runs_dir, "H-1")
    sess = HeadQASession(llm, store, case, submit_mode=mode, ts=ts)
    if start:
        sess.call("start_case", {"reason": "the case just arrived"})
    return sess, llm, store, fake


R = {"reason": "test"}


def test_nine_tools_from_one_source():
    assert TOOL_NAMES == ["start_case", "get_sheet_diff", "lookup_ingredient", "add_focus_item", "zoom_check", "hunt",
                          "second_opinion", "settle", "submit_verdicts"]
    for t in TOOL_SCHEMAS:
        assert "reason" in t["parameters"]["required"] and t["description"]


def test_brief_has_the_design_fields_and_never_the_photo(tmp_path):
    sess, *_ = setup(tmp_path)
    b = sess.brief()
    for k in ("case_id", "trigger", "paperwork", "target_version", "compare_versions", "sheet", "blind_look", "watch_list", "budget"):
        assert k in b
    assert b["watch_list"][0]["kind"] == "extra" and b["budget"]["tool_calls_left"] == 14
    assert "photo_path" not in json.dumps(b) and ".jpg" not in json.dumps(b)
    # the photo step's own words and the link table, never an ingredient ID from the photo step
    assert all("ingredient_id" not in i and i["description"] for i in b["blind_look"])
    assert {l["status"] for l in b["links"]} <= {"linked", "needs_closeup", "unlinked", "needs_person"}


def test_the_worked_example_end_to_end(tmp_path):
    sess, llm, store, fake = setup(tmp_path)
    sess.brief()
    d = sess.call("get_sheet_diff", {"a": "XX-bowl-v2", "b": "XX-bowl-v1", **R})
    assert d["differences"][0]["ingredient_id"] == "basil"
    f = sess.call("add_focus_item", {"ingredient_id": "basil", "why": "sheet_diff", **R})
    assert f["result"] == "merged" and f["watch_id"] == "W1"
    z = sess.call("zoom_check", {"watch_id": "W1", "region": "item:3", **R})
    assert z["result"] == "problem_present" and z["own_box"] and z["answers"] == ["basil", "basil"]
    v = sess.call("submit_verdicts", {"verdicts": json.dumps([{"watch_id": "W1", "verdict": "confirmed", "evidence_ids": [z["evidence_id"]],
                                                               "sentence": "Basil is on top, but the new recipe has none."}]), **R})
    assert v["result"] == "accepted"
    assert store.load("X01", "verdicts.head_qa.json")[0]["verdict"] == "confirmed"
    assert sess.call("zoom_check", {"watch_id": "W1", "region": "item:3", **R})["error"].startswith("the investigation is closed")
    log = (store.run_dir / "X01" / "tool_calls.jsonl").read_text().splitlines()
    assert len(log) == 6 and json.loads(log[0])["tool"] == "start_case" and all(json.loads(l)["reason"] == "test" for l in log[1:])


def test_no_reason_bad_region_unknown_item_cost_nothing(tmp_path):
    sess, llm, store, fake = setup(tmp_path)
    sess.brief()
    n = len(fake.calls)
    assert "reason" in sess.call("zoom_check", {"watch_id": "W1", "region": "item:3"})["error"]
    assert "error" in sess.call("zoom_check", {"watch_id": "W1", "region": "[500, 10, 100, 20]", **R})
    assert "error" in sess.call("zoom_check", {"watch_id": "W9", "region": "item:3", **R})
    assert "error" in sess.call("add_focus_item", {"ingredient_id": "made_up", "why": "other", **R})
    assert "error" in sess.call("hunt", {"watch_id": "W1", **R})  # an extra has a box: zoom, not hunt
    assert sess.budget_left()["tool_calls_left"] == 14 and len(fake.calls) == n


def test_watch_list_only_grows(tmp_path):
    sess, *_ = setup(tmp_path)
    sess.brief()
    before = len(sess.watch)
    assert sess.call("add_focus_item", {"ingredient_id": "carrot", "why": "other", **R})["result"] in ("merged", "added")
    assert sess.call("add_focus_item", {"ingredient_id": "cress", "why": "edit_note", **R})["result"] == "merged"
    assert len(sess.watch) >= before
    assert "remove" not in " ".join(TOOL_NAMES)


def test_the_15th_call_is_refused_but_submit_still_works(tmp_path):
    sess, *_ = setup(tmp_path)
    sess.brief()
    for _ in range(14):
        assert "matches" in sess.call("lookup_ingredient", {"name": "basil", **R})
    r = sess.call("lookup_ingredient", {"name": "basil", **R})
    assert r.get("budget") == "used up"
    v = sess.call("submit_verdicts", {"verdicts": json.dumps([{"watch_id": "W1", "verdict": "unsure", "evidence_ids": [],
                                                               "sentence": "Budget used up before I could look."}]), **R})
    assert v["result"] == "accepted"


def test_time_limit_stops_tools(tmp_path):
    sess, *_ = setup(tmp_path)
    sess.brief()
    sess.st["started"] = time.time() - BUDGET["seconds"] - 1
    assert sess.call("lookup_ingredient", {"name": "basil", **R}).get("budget") == "used up"


def test_a_check_that_cant_finish_in_the_time_left_is_refused(tmp_path):
    # a plate search started with 82 s left took 94 s, so Head QA had no time to submit
    # before n8n's 300-second cut-off. A call that can't finish before the time limit is refused, free
    sess, *_ = setup(tmp_path)
    sess.brief()
    sess.st["started"] = time.time() - BUDGET["seconds"] + SECONDS_NEEDED["hunt"] - 10
    r = sess.call("hunt", {"watch_id": "W1", **R})
    assert r.get("budget") == "time" and "submit" in r["message"].lower() and sess.st["used"]["zoom_units"] == 0
    assert "evidence_id" in sess.call("zoom_check", {"watch_id": "W1", "region": "item:3", **R})  # a close-up still fits
    sess.st["started"] = time.time() - BUDGET["seconds"] + SECONDS_NEEDED["zoom_check"] - 5
    assert sess.call("zoom_check", {"watch_id": "W1", "region": "item:3", **R}).get("budget") == "time"


def test_head_qas_hunt_gets_a_deadline_that_leaves_time_to_submit(tmp_path):
    # a plate search started with 144 s left took about 204 s. Head QA's hunts now carry a
    # deadline, the time limit less SUBMIT_RESERVE, and the result tells Head QA when a search stopped early
    sess, *_ = setup(tmp_path)
    sess.brief()
    seen = {}

    def spy(w, deadline=None):  # the search itself is tested in test_investigation.py; here, only what the session passes
        seen["deadline"] = deadline
        return {"evidence_id": "E1", "watch_id": w.watch_id, "type": "hunt", "result": "unsure", "reading": "unsure",
                "stopped_for_time": True}

    sess.inv.hunt = spy
    sess.watch.append(WatchItem("W9", "missing", "candidate", ingredient_id="lentils", side="must_see", main=True))
    r = sess.call("hunt", {"watch_id": "W9", **R})
    want = sess.st["started"] + BUDGET["seconds"] - SUBMIT_RESERVE
    assert abs(seen["deadline"] - want) < 1, r
    assert r.get("result") == "unsure", r
    assert "time" in r["note"].lower() and "submit" in r["note"].lower()


def test_zoom_units_run_out(tmp_path):
    sess, *_ = setup(tmp_path)
    sess.brief()
    for _ in range(6):
        sess.call("zoom_check", {"watch_id": "W1", "region": "item:3", **R})
    assert sess.call("zoom_check", {"watch_id": "W1", "region": "item:3", **R}).get("budget") == "used up"


def test_budget_gives_every_watched_item_one_check():
    # a case with 2 photo items and 3 missing foods needs 2 zooms and 3 plate searches
    # (8 units); the fixed 6 left the last food "couldn't check" in 16 of 69 cases
    extra = [WatchItem(f"W{i}", "extra", "candidate", item_n=i) for i in (1, 2)]
    missing = [WatchItem(f"W{i}", "missing", "candidate", ingredient_id=f"food{i}") for i in (3, 4, 5)]
    b = budget_for(extra + missing)
    assert b["zoom_units"] == 2 * 1 + 3 * 2 + 2 and b["seconds"] == BUDGET["seconds"]
    # one settle per watched item, and the tool calls to use them
    assert b["settles"] == 5 and b["tool_calls"] == 2 * 5 + 8
    assert budget_for(extra[:1]) == BUDGET  # a small case keeps the old floor
    big = budget_for([WatchItem(f"W{i}", "missing", "candidate", ingredient_id=f"f{i}") for i in range(16)])
    assert big["zoom_units"] == BUDGET_CAP["zoom_units"] and big["tool_calls"] == BUDGET_CAP["tool_calls"]
    assert big["settles"] == BUDGET_CAP["settles"]


def test_the_session_uses_the_budget_for_its_watch_list(tmp_path):
    sess, *_ = setup(tmp_path)
    b = sess.brief()
    want = budget_for(sess.watch)
    assert b["budget"]["zoom_units_left"] == want["zoom_units"] and sess.st["budget"] == want


def test_money_stop_refuses_tools_but_not_submit(tmp_path):
    sess, llm, *_ = setup(tmp_path)
    sess.brief()
    llm.budget.limit = 0.0
    assert sess.call("zoom_check", {"watch_id": "W1", "region": "item:3", **R}).get("money_stop")
    assert sess.call("submit_verdicts", {"verdicts": json.dumps([{"watch_id": "W1", "verdict": "unsure", "evidence_ids": [],
                                                                  "sentence": "Money stop."}]), **R})["result"] == "accepted"


def test_two_invalid_submissions_mean_head_qa_failed(tmp_path):
    sess, *_ = setup(tmp_path)
    sess.brief()
    bad = json.dumps([{"watch_id": "W1", "verdict": "confirmed", "evidence_ids": [], "sentence": "Looks like it."}])
    r1 = sess.call("submit_verdicts", {"verdicts": bad, **R})
    assert r1["result"] == "rejected" and "Fix these" in r1["message"]
    r2 = sess.call("submit_verdicts", {"verdicts": bad, **R})
    assert r2["result"] == "rejected" and sess.st["status"] == "head_qa_failed"
    assert sess.st["rejections"] and len(sess.st["rejections"]) == 2


def test_state_survives_between_web_requests(tmp_path):
    sess, llm, store, fake = setup(tmp_path)
    sess.brief()
    z = sess.call("zoom_check", {"watch_id": "W1", "region": "item:3", **R})
    again = HeadQASession(llm, store, "X01")
    assert again.budget_left()["zoom_units_left"] == 5 and again.inv.evidence[0]["evidence_id"] == z["evidence_id"]


def test_derived_mode_sets_the_verdict_from_the_evidence(tmp_path):
    sess, *_ = setup(tmp_path, mode="derived")
    sess.brief()
    z = sess.call("zoom_check", {"watch_id": "W1", "region": "item:3", **R})
    r = sess.call("submit_verdicts", {"verdicts": json.dumps([{"watch_id": "W1", "sentence": "Basil on top, not in the recipe."}]), **R})
    assert r["result"] == "accepted"
    assert sess.store.load("X01", "verdicts.head_qa.json")[0]["verdict"] == "confirmed"


def test_agent_cost_counts_the_whole_conversation_each_turn(tmp_path):
    sess, llm, *_ = setup(tmp_path)  # turn 1: start_case, whose result is the brief
    turns = [sess.st["agent"]["input_chars"]]
    for name in ("basil", "cress"):
        before = sess.st["agent"]["input_chars"]
        sess.call("lookup_ingredient", {"name": name, **R})
        turns.append(sess.st["agent"]["input_chars"] - before)
    # each turn re-sends everything before it: the second turn carries the whole brief, the third one more call
    assert turns[0] < turns[1] < turns[2] and turns[1] - turns[0] > len(json.dumps(sess.brief())) // 2
    led = [json.loads(l) for l in llm.budget.ledger.read_text().splitlines()]
    assert any(e.get("purpose") == "head_qa_turn" and e.get("estimated") for e in led)


# ---- start_case


def test_every_tool_refuses_until_start_case_has_run(tmp_path):
    sess, llm, store, fake = setup(tmp_path, start=False)
    for name in ("get_sheet_diff", "zoom_check", "hunt", "submit_verdicts"):
        assert sess.call(name, {"reason": "test", "watch_id": "W1", "verdicts": "[]"})["error"].startswith("start the case first")
    assert fake.calls == []  # nothing ran, nothing was spent
    b = sess.call("start_case", R)
    assert b["watch_list"] and fake.calls.count("blind_look") == 1


def test_a_second_start_case_returns_the_saved_brief_and_rebuilds_nothing(tmp_path):
    sess, llm, store, fake = setup(tmp_path)
    sess.call("add_focus_item", {"ingredient_id": "basil", "why": "other", **R})
    watch_before = [w.to_dict() for w in sess.watch]
    calls_before = list(fake.calls)
    again = HeadQASession(llm, store, "X01").call("start_case", R)
    assert "nothing was rebuilt" in again["note"] and fake.calls == calls_before
    assert [w.to_dict() for w in HeadQASession(llm, store, "X01").watch] == watch_before  # its own list, seeded once
    assert sess.st["used"]["tool_calls"] == 1  # start_case costs no budget


def test_special_checks_become_focus_items_on_both_paths(tmp_path):
    from engine.fixed_path import finish_fixed, load_core
    ts = make_test_set(tmp_path)
    cases = json.loads(ts.cases_file.read_text())
    cases["cases"][1]["special_checks"] = [{"food": "Rucola", "check": "must_not_show"}, {"food": "Basilikum", "check": "must_show"},
                                           {"food": "zzz", "check": "must_show"}]
    ts.cases_file.write_text(json.dumps(cases))
    s = Settings(project="t", location="global", private_dir=tmp_path, budget_usd=10.0,
                 model_vision="gemini-4-carbon", model_recipe="gemini-4-carbon", model_head_qa="gemini-4-hydrogen")
    llm = LLM(s, transport=FakeAll())
    store = CaseStore(s.runs_dir, "H-9")
    b = HeadQASession(llm, store, "X02", ts=ts).call("start_case", R)
    special = {w["ingredient_id"]: w["side"] for w in b["watch_list"] if w["from"] == "special_check"}
    # rocket must not show: a new focus item; basil must show: the photo's herb is linked to it, so a new must-see focus item
    assert special == {"rocket": "not_allowed", "basil": "must_see"}
    assert b["special_checks_not_understood"][0]["food"] == "zzz"
    core = load_core(store, "X02")
    fixed_watch = finish_fixed(llm, core["case"], core, store)["watch"]
    assert {w.ingredient_id for w in fixed_watch if w.origin == "special_check"} == {"rocket", "basil"}


def test_the_head_qas_zoom_checks_the_recipe_food_first_like_the_rules_path(tmp_path):
    # the same shared close-up code: an answer that looks like a recipe food is checked against it first (recipe first)
    sess, llm, store, fake = setup(tmp_path)
    sheet = store.load("X01", "sheet.XX-bowl-v2.json")
    sheet["rows"].append({**sheet["rows"][0], "ingredient_id": "mint", "kind": "mint", "visible": "may_see", "main": False,
                          "looks_like": "torn mint leaves over the lentils", "component_ids": ["K9"]})
    store.save("X01", "sheet.XX-bowl-v2.json", sheet)
    sess = HeadQASession(llm, store, "X01")
    z = sess.call("zoom_check", {"watch_id": "W1", "region": "item:3", **R})  # the fake answers basil, a look-alike of mint
    assert z["reading"] == "recipe_first_extra" and z["result"] == "problem_present"
    assert z["recipe_first"] == "asked twice whether it is the recipe's mint, as the sheet describes it, or basil: basil, basil"
    assert fake.calls.count("zoom_ask") == 4 and "zoom_presence" not in fake.calls


def test_an_item_the_head_qa_never_looked_at_takes_the_rules_paths_checked_answer(tmp_path):
    # time ran out, and broccoli was left "unsure" with no evidence while the rules path had
    # checked it (a second opinion on top of a first look). The rules' answer is used, its evidence renamed.
    from engine.core import CaseStore
    from engine.head_qa_tools import head_qa_record
    from engine.trace import evidence_file
    store = CaseStore(tmp_path, "E-T")
    store.save("C1", "verdicts.head_qa.json", [
        {"watch_id": "W1", "watch_key": "missing:rice", "verdict": "dropped", "evidence_ids": ["E1"], "sentence": "Rice is there."},
        {"watch_id": "W2", "watch_key": "missing:broccoli", "verdict": "unsure", "evidence_ids": [], "sentence": "Time ran out."}])
    store.save("C1", "verdicts.fixed.json", [
        {"watch_id": "W1", "watch_key": "missing:rice", "verdict": "dropped", "evidence_ids": ["E1"], "sentence": "r"},
        {"watch_id": "W5", "watch_key": "missing:broccoli", "verdict": "confirmed", "evidence_ids": ["E3"], "sentence": "No broccoli."}])
    (store.run_dir / "C1" / "evidence").mkdir(parents=True)
    store.save("C1", "evidence/head_qa.E1.json", {"evidence_id": "E1", "path": "head_qa"})
    store.save("C1", "evidence/fixed.E1.json", {"evidence_id": "E1", "path": "fixed"})
    store.save("C1", "evidence/fixed.E2.json", {"evidence_id": "E2", "path": "fixed", "replaced_by": "E3"})
    store.save("C1", "evidence/fixed.E3.json", {"evidence_id": "E3", "path": "fixed", "replaces": "E2"})
    verdicts, evidence = head_qa_record(store, "C1")
    assert verdicts[0]["verdict"] == "dropped" and "filled_by" not in verdicts[0]
    assert verdicts[1] | {"head_qa_said": None} == {"watch_id": "W2", "watch_key": "missing:broccoli", "verdict": "confirmed",
                                                    "evidence_ids": ["R3"], "sentence": "No broccoli.", "filled_by": "rules", "head_qa_said": None}
    assert [e["evidence_id"] for e in evidence] == ["E1", "R2", "R3"] and evidence[2]["replaces"] == "R2"
    assert evidence_file("head_qa", "R3") == "evidence/fixed.E3.json"
