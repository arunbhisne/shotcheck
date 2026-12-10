"""The engine endpoints in the child workflow's order (the case request, the Head QA's tools with
start_case first, then the steps after the agent, and the fallback). A fake model; made-up case."""

import json

from fastapi.testclient import TestClient

from engine.api import create_app
from engine.config import Settings
from engine.llm import LLM
from test_run_fixed import FakeAll, make_test_set


def client(tmp_path, budget=10.0, transport=None):
    s = Settings(project="t", location="global", private_dir=tmp_path, budget_usd=budget,
                 model_vision="gemini-4-carbon", model_recipe="gemini-4-carbon", model_head_qa="gemini-4-hydrogen")
    make_test_set(tmp_path)
    fake = transport or FakeAll()
    return TestClient(create_app(s, LLM(s, transport=fake))), fake, s


def tool(c, base, tool_name, **args):
    return c.post(f"{base}/tools/{tool_name}", json={"reason": "test", **args}).json()


def start(c, run="N-1", cid="X01"):
    """What the Head QA does first: read the case request, then call start_case."""
    base = f"/runs/{run}/cases/{cid}"
    req = c.get(f"{base}/request").json()
    assert req["case_id"] == cid and "special_checks" in req
    b = tool(c, base, "start_case")
    assert "watch_list" in b, b
    return base, b


def test_child_workflow_order_with_an_accepted_head_qa(tmp_path):
    c, fake, s = client(tmp_path)
    assert [t["name"] for t in c.get("/tools/schema").json()["tools"]][-1] == "submit_verdicts"
    assert c.get("/runs/N-1/cases").json()["cases"] == [{"case_id": "X01"}, {"case_id": "X02"}]
    base, b = start(c)
    assert b["watch_list"][0]["watch_id"] == "W1"
    tool(c, base, "get_sheet_diff", a="XX-bowl-v2", b="XX-bowl-v1")
    tool(c, base, "add_focus_item", ingredient_id="basil", why="sheet_diff")
    z = tool(c, base, "zoom_check", watch_id="W1", region="item:3")
    v = tool(c, base, "submit_verdicts", verdicts=json.dumps([{"watch_id": "W1", "verdict": "confirmed",
                                                                "evidence_ids": [z["evidence_id"]], "sentence": "Basil on top."}]))
    assert v["result"] == "accepted"
    zoom_calls = fake.calls.count("zoom_ask")
    assert c.post(f"{base}/investigate_fixed").status_code == 200
    assert fake.calls.count("zoom_ask") == zoom_calls  # the fixed path asked the same questions: cache hits
    assert c.post(f"{base}/choose").json()["chosen"] == "head_qa"
    assert c.post(f"{base}/severity").json() == {"fixed": 1, "head_qa": 1}
    st = c.post(f"{base}/case_file", json={"intermediate_steps": [{"action": "made-up"}]}).json()
    assert st["status"] == "done" and st["chosen"] == "head_qa" and st["flags"] == 1
    md = (tmp_path / "runs" / "N-1" / "X01" / "case_file.md").read_text()
    assert "Head QA tool calls" in md and "Decided by: the Head QA" in md
    assert (tmp_path / "runs" / "N-1" / "X01" / "head_qa_steps.json").exists()


def test_agent_that_never_submits_falls_back_to_the_rules(tmp_path):
    c, fake, s = client(tmp_path)
    base, _ = start(c)
    tool(c, base, "lookup_ingredient", name="basil")
    c.post(f"{base}/investigate_fixed")
    ch = c.post(f"{base}/choose").json()
    assert ch["chosen"] == "fixed" and ch["why"].startswith("Head QA failed")
    c.post(f"{base}/severity")
    assert c.post(f"{base}/case_file").json()["chosen"] == "fixed"


def test_parent_fallback_after_a_timeout(tmp_path):
    c, fake, s = client(tmp_path)
    base, _ = start(c)
    r = c.post(f"{base}/finish_fallback", json={"why": "child timed out after 300 s"}).json()
    assert r["status"] == "done" and r["chosen"] == "fixed"
    state = json.loads((tmp_path / "runs" / "N-1" / "X01" / "head_qa_state.json").read_text())
    assert state["status"] == "head_qa_failed" and "timed out" in state["fail_reason"]


def test_the_fixed_path_starts_the_case_itself_when_the_head_qa_never_did(tmp_path):
    c, fake, s = client(tmp_path)
    r = c.post("/runs/N-1/cases/X01/finish_fallback", json={"why": "the model was refused"}).json()
    assert r["status"] == "done" and r["chosen"] == "fixed"
    assert fake.calls.count("link_items") == 1
    # the workflow's own reason is kept, so the case file says why the Head QA never started
    ch = json.loads((tmp_path / "runs" / "N-1" / "X01" / "choice.json").read_text())
    assert "never started" in ch["why"] and "the model was refused" in ch["why"]


def test_head_qa_that_errors_before_start_case_falls_back_with_the_same_steps(tmp_path):
    c, fake, s = client(tmp_path)
    base = "/runs/N-1/cases/X01"
    assert tool(c, base, "zoom_check", watch_id="W1", region="item:3")["error"].startswith("start the case first")
    assert c.post(f"{base}/investigate_fixed").status_code == 200  # the fixed path starts the case itself
    ch = c.post(f"{base}/choose").json()
    assert ch["chosen"] == "fixed" and "start_case" in ch["why"]


def test_core_failure_returns_an_error_for_the_error_branch(tmp_path):
    class Broken(FakeAll):
        def send(self, req, extra_text=None):
            if req.purpose == "blind_look":
                return "nope", {"prompt_token_count": 1, "candidates_token_count": 1}
            return super().send(req, extra_text)

    c, fake, s = client(tmp_path, transport=Broken())
    r = tool(c, "/runs/N-1/cases/X01", "start_case")
    assert r["error"].startswith("this case can't be checked")  # the agent is told to stop
    assert c.post("/runs/N-1/cases/X01/investigate_fixed").status_code == 500  # the fixed path fails the same way
    assert c.post("/runs/N-1/cases/X01/finish_fallback", json={"why": "blind look failed"}).json()["status"] == "couldnt_check"


def test_money_stop_stops_the_parent_loop(tmp_path):
    c, fake, s = client(tmp_path, budget=0.0)
    assert c.get("/runs/N-1/cases").json()["money_stop"] is True
    assert c.get("/runs/N-1/cases/X01/request").status_code == 402
    assert c.post("/runs/N-1/cases/X01/finish_fallback").json()["status"] == "not_run"


def test_bad_run_ids_and_cases_are_refused(tmp_path):
    c, fake, s = client(tmp_path)
    assert c.get("/runs/..%2F..%2Fx/cases/X01/request").status_code in (400, 404)
    assert c.get("/runs/N-1/cases/NOPE/request").status_code == 404


def test_e002_report_lists_where_the_paths_differed(tmp_path):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
    from compare_paths import compare_run, report

    c, fake, s = client(tmp_path)
    for cid in ("X01", "X02"):
        base, _ = start(c, cid=cid)
        if cid == "X01":  # the Head QA adds the focus item, zooms, submits
            tool(c, base, "add_focus_item", ingredient_id="basil", why="sheet_diff")
            z = tool(c, base, "zoom_check", watch_id="W1", region="item:3")
            tool(c, base, "submit_verdicts", verdicts=json.dumps([{"watch_id": "W1", "verdict": "confirmed",
                                                                    "evidence_ids": [z["evidence_id"]], "sentence": "s"}]))
        for step in ("investigate_fixed", "choose", "severity", "case_file"):
            assert c.post(f"{base}/{step}").status_code == 200, step
    (tmp_path / "test-set" / "answers").mkdir()
    (tmp_path / "test-set" / "answers" / "answers.json").write_text(json.dumps({"answers": {
        "X01": {"verdict": "doesnt_match", "seconds": 10, "problems": [{"ingredient_text": "basil", "ingredient_id": "basil", "kind": "extra"}]},
        "X02": {"verdict": "matches", "seconds": 8, "problems": []}}}))
    o = compare_run("N-1", s)
    assert o["head_qa_failures"]["k"] == 1  # X02: the agent never submitted, so the rules decided
    assert o["score_head_qa"]["catch_rate"]["k"] == 1 and o["score_fixed"]["catch_rate"]["k"] == 1
    md = report(o)
    assert "X01" in md and "Sensible choice" in md


def test_overlapping_tool_calls_on_one_case_take_turns(tmp_path):
    # two tool calls on one case ran at the same time; each loaded the saved state, both numbered
    # their evidence E2, and the later save wrote over the earlier. Calls on one case now take turns
    import threading
    import time

    class Slow(FakeAll):
        def send(self, req, extra_text=None):
            if req.purpose == "zoom_ask":
                time.sleep(0.3)
            return super().send(req, extra_text)

    c, fake, s = client(tmp_path, transport=Slow())
    base, b = start(c)
    out = []
    ts = [threading.Thread(target=lambda r=r: out.append(tool(c, base, "zoom_check", watch_id="W1", region=r)))
          for r in ("item:1", "item:3")]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(o["evidence_id"] for o in out) == ["E1", "E2"], out
    left = b["budget"]["zoom_units_left"]
    assert sorted(o["budget_left"]["zoom_units_left"] for o in out) == [left - 2, left - 1]  # both calls are counted
