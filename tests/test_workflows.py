"""The n8n workflows are generated from the engine's tool schema, and check-workflow catches drift."""

import copy

from engine.api import check_workflow, child_workflow, parent_workflow
from engine.config import Settings
from engine.head_qa_tools import TOOL_NAMES

S = Settings(project="p", location="global", private_dir=__import__("pathlib").Path("/tmp/none"), budget_usd=10.0,
             model_vision="gemini-4-carbon", model_recipe="gemini-4-carbon", model_head_qa="gemini-4-hydrogen")


def test_generated_child_passes_and_has_the_design_layout():
    wf = child_workflow(S)
    assert check_workflow(wf, S) == []
    names = [n["name"] for n in wf["nodes"]]
    for n in ("Case request", "Head QA", "Rules path", "Chooser", "Rule Keeper", "Case file", "Couldn't check", *TOOL_NAMES):
        assert n in names
    # the standard steps run inside start_case, so the Head QA comes right after the case request
    assert not {"Photo Prep", "Recipe Reader", "Photo Looker", "Comparer", "Case brief"} & set(names)
    assert wf["connections"]["Case request"]["main"][0][0]["node"] == "Head QA" and len(TOOL_NAMES) == 9
    agent = next(n for n in wf["nodes"] if n["name"] == "Head QA")
    assert agent["onError"] == "continueRegularOutput"  # an agent error still reaches the fixed path
    model = next(n for n in wf["nodes"] if n["name"] == "Gemini (Vertex)")
    assert model["parameters"]["location"] == "us"  # n8n's node has no fallback
    assert wf["pinData"] == {}


def test_check_workflow_fails_on_an_edited_copy():
    wf = child_workflow(S)
    bad = copy.deepcopy(wf)
    zoom = next(n for n in bad["nodes"] if n["name"] == "zoom_check")
    zoom["parameters"]["toolDescription"] = "zoom somewhere"
    zoom["parameters"]["bodyParameters"]["parameters"].pop(0)
    assert any("description differs" in p for p in check_workflow(bad, S))
    assert any("parameters" in p for p in check_workflow(bad, S))
    bad2 = copy.deepcopy(wf)
    bad2["nodes"] = [n for n in bad2["nodes"] if n["name"] != "hunt"]
    assert "tool node 'hunt' is missing" in check_workflow(bad2, S)
    bad3 = copy.deepcopy(wf)
    next(n for n in bad3["nodes"] if n["name"] == "Head QA")["parameters"]["options"]["maxIterations"] = 50
    assert any("max iterations" in p for p in check_workflow(bad3, S))
    bad4 = copy.deepcopy(wf)
    bad4["pinData"] = {"Head QA": [{"json": {}}]}
    assert any("pinned data" in p for p in check_workflow(bad4, S))
    bad5 = copy.deepcopy(wf)
    bad5["nodes"].append({"name": "Photo Looker", "type": "n8n-nodes-base.httpRequest", "parameters": {}})
    assert any("inside start_case" in p for p in check_workflow(bad5, S))


def test_tools_take_the_case_from_the_workflow_not_the_model():
    wf = child_workflow(S)
    for n in wf["nodes"]:
        if n["type"] == "n8n-nodes-base.httpRequestTool":
            assert "case_id" not in str(n["parameters"]["bodyParameters"])
            assert "$('Start').first().json.case_id" in n["parameters"]["url"]


def test_parent_loops_and_falls_back():
    wf = parent_workflow(S, "E-009")
    assert "/runs/E-009/cases?as=items" in wf["nodes"][1]["parameters"]["url"]
    assert wf["connections"]["Check one case"]["main"][1][0]["node"] == "If the child failed: fallback"


def test_a_slow_fallback_never_stops_the_run():
    # the rules path finishing a case took longer than n8n's default wait; the aborted request stopped
    # the whole run after 20 of 104 cases. The fallback waits up to 15 minutes, and if it still fails the loop goes on
    wf = parent_workflow(S, "E-009")
    fb = next(n for n in wf["nodes"] if n["name"] == "If the child failed: fallback")
    assert fb["onError"] == "continueRegularOutput" and fb["parameters"]["options"]["timeout"] >= 600_000
    assert wf["connections"]["If the child failed: fallback"]["main"][0][0]["node"] == "One case at a time"


def test_the_credential_goes_only_into_import_copies():
    from engine.api import with_credential
    wf = child_workflow(S)
    assert not any("credentials" in n for n in wf["nodes"])
    c = with_credential(wf, {"id": "abc", "name": "x"})
    assert next(n for n in c["nodes"] if n["name"] == "Gemini (Vertex)")["credentials"]["googleApi"]["id"] == "abc"


def test_tool_calls_wait_longer_than_any_check_can_take():
    # a plate search took about 140 s; n8n gave up at 120 s, Head QA retried, and the first search
    # finished later and wrote over the other call's evidence. n8n must wait as long as Head QA's whole time limit
    from engine.head_qa_tools import BUDGET
    wf = child_workflow(S)
    hunt = next(n for n in wf["nodes"] if n["name"] == "hunt")
    assert hunt["parameters"]["options"]["timeout"] >= BUDGET["seconds"] * 1000
    bad = copy.deepcopy(wf)
    next(n for n in bad["nodes"] if n["name"] == "hunt")["parameters"]["options"]["timeout"] = 120000
    assert any("hunt: n8n's tool timeout" in p for p in check_workflow(bad, S))


def test_a_case_that_uses_all_its_head_qa_time_still_gets_its_rules_path():
    # the child workflow stopped at 300 s, 60 s after Head QA's 240 s; 9 cases were cut off after a full
    # Head QA run and fell back. After Head QA's whole limit, the rules path, Rule Keeper and case file get 5 minutes or more
    from engine.head_qa_tools import BUDGET
    wf = child_workflow(S)
    assert wf["settings"]["executionTimeout"] - BUDGET["seconds"] >= 300
    rules_path = next(n for n in wf["nodes"] if n["name"] == "Rules path")
    assert rules_path["parameters"]["options"]["timeout"] >= 300_000


def test_a_busy_answer_from_google_is_retried_before_the_head_qa_gives_up():
    # Google answered 429 "too many requests" on the Head QA's first turn, and the case fell back
    # to the rules path without a single retry
    wf = child_workflow(S)
    agent = next(n for n in wf["nodes"] if n["name"] == "Head QA")
    assert agent.get("retryOnFail") is True
    assert agent.get("maxTries") == 5 and agent.get("waitBetweenTries") == 5000  # n8n's own upper limits
    del agent["retryOnFail"]
    assert any("retry" in p for p in check_workflow(wf, S))
