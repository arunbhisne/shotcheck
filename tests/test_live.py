"""Try it: a person's recipe and photo become a check, it runs (n8n first, the rules path when n8n is off),
its progress reads as plain sentences, and the inbox folder is a second way in. A fake model; made-up recipes."""

import base64
import io
import time

import pytest
from fastapi.testclient import TestClient
from PIL import Image as PILImage

from engine.api import create_app, live_workflow
from engine.live import LiveError, Names, clean_recipe, humanize, paste_problems, stages_for
from engine.llm import LLM
from test_run_fixed import FakeAll, make_test_set, settings

RECIPE = {"title": "Bowl (made-up)", "servings": 2, "steps": ["Roast the carrots.", "Simmer the lentils."],
          "ingredients": [{"name": "Carrot", "amount": "", "unit": ""}, {"name": "Lentils", "amount": "", "unit": ""}]}


def photo_bytes(w=800, h=600) -> bytes:
    im = PILImage.new("RGB", (w, h))
    im.putdata([((x * 3) % 256, (y * 7) % 256, 90) for y in range(h) for x in range(w)])
    buf = io.BytesIO()
    im.save(buf, format="JPEG")
    return buf.getvalue()


def app(tmp_path, monkeypatch):
    monkeypatch.setenv("SHOTCHECK_N8N_URL", "http://127.0.0.1:9")  # nothing listens: n8n is "off"
    monkeypatch.setenv("SHOTCHECK_INBOX_DIR", str(tmp_path / "inbox"))
    make_test_set(tmp_path)
    s = settings(tmp_path)
    a = create_app(s, LLM(s, transport=FakeAll()))
    return TestClient(a), a.state.live


def wait_done(live, cid, secs=20):
    t0 = time.monotonic()
    while time.monotonic() - t0 < secs:
        if (live.store.load(cid, "live.json") or {}).get("state") in ("done", "failed", "couldnt_check"):
            return live.store.load(cid, "live.json")
        time.sleep(0.05)
    raise AssertionError("the check never finished")


def test_a_check_with_n8n_off_runs_on_the_rules_path_and_reads_back(tmp_path, monkeypatch):
    c, live = app(tmp_path, monkeypatch)
    data = "data:image/jpeg;base64," + base64.b64encode(photo_bytes()).decode()
    r = c.post("/api/checks", json={"recipe": RECIPE, "photo": data}).json()
    assert r["case_id"] == "L001" and r["page"] == "/checks/L001"
    st = wait_done(live, "L001")
    assert st["state"] == "done" and st["path"] == "fixed" and "n8n" in st["fallback_why"]
    p = c.get("/api/checks/L001/progress").json()
    assert [s["state"] for s in p["stages"]] == ["done"] * 5 and p["feed"][-1]["text"] == "Done"
    res = c.get("/api/checks/L001/result").json()
    assert res["state"] == "done" and res["chosen"] == "fixed" and res["recipe"]["title"] == "Bowl (made-up)"
    assert c.get("/photo/photo_live_001").status_code == 200
    assert c.get("/api/checks").json()["checks"][0]["state"] == "done"
    assert c.get("/checks/L001").status_code == 200 and "Does the photo match the recipe?" in c.get("/").text


def test_a_photo_too_small_or_a_thin_recipe_is_refused_in_plain_words(tmp_path, monkeypatch):
    c, _ = app(tmp_path, monkeypatch)
    small = base64.b64encode(photo_bytes(300, 200)).decode()
    r = c.post("/api/checks", json={"recipe": RECIPE, "photo": small})
    assert r.status_code == 400 and "480 pixels" in r.json()["error"]
    r = c.post("/api/checks", json={"recipe": {**RECIPE, "steps": []}, "photo": small})
    assert r.status_code == 400 and "method" in r.json()["error"]
    with pytest.raises(LiveError):
        clean_recipe({"ingredients": [{"name": "Salt"}], "steps": ["Cook."]})


def test_the_inbox_turns_a_photo_and_its_recipe_into_a_check(tmp_path, monkeypatch):
    _, live = app(tmp_path, monkeypatch)
    live.inbox.mkdir(parents=True, exist_ok=True)
    (live.inbox / "bowl.jpg").write_bytes(photo_bytes())
    (live.inbox / "bowl.txt").write_text("the recipe text")
    (live.inbox / "alone.jpg").write_bytes(photo_bytes())  # no recipe yet: it waits
    old = time.time() - 10
    import os

    for n in ("bowl.jpg", "bowl.txt", "alone.jpg"):
        os.utime(live.inbox / n, (old, old))
    made = live.scan_inbox(read=lambda text: RECIPE)
    assert made == ["L001"]
    assert (live.inbox / "done" / "L001-bowl.jpg").exists() and (live.inbox / "alone.jpg").exists()
    assert live.case("L001")["source"] == "live/inbox"
    wait_done(live, "L001")


def test_the_copy_of_a_pasted_recipe_must_come_from_the_text():
    text = "Lentil bowl\n- 200 g lentils\n- 1 carrot\n1. Simmer the lentils for 20 minutes until soft."
    good = {"ingredients": [{"name": "lentils"}, {"name": "carrot"}], "steps": ["Simmer the lentils for 20 minutes until soft."]}
    assert paste_problems(good, text) == []
    bad = {"ingredients": [{"name": "basil"}], "steps": ["Add basil and serve right away now."]}
    assert len(paste_problems(bad, text)) == 2


def test_progress_reads_as_sentences():
    names = Names({"items": [{"item_n": 3, "name": "sugar snap peas"}]},
                  [{"watch_id": "W2", "kind": "extra", "item_n": 3}, {"watch_id": "W9", "kind": "missing", "ingredient_id": "lime"}], [])
    ev = lambda step, what, who="x", **refs: {"n": 1, "at": "t", "step": step, "what": what, "who": who, "refs": refs}
    assert humanize(ev("manager", 'zoom_check {"watch_id": "W2", "region": "item:3"} → problem_present', "AI manager (Head QA)", watch_id="W2"),
                    names)["text"] == "Zoomed in on the sugar snap peas: a problem"
    assert humanize(ev("photo", "listed 10 items without seeing the recipe: 1 rice"), names)["text"].startswith("Found 10 items")
    assert humanize(ev("ai_call", "zoom_ask from the cache"), names) is None
    events = [ev("recipe", "r"), ev("photo", "p"), ev("watch", "W2: watch extra item 3", path="head_qa", watch_id="W2"),
              ev("check", "E1 … → problem_present", path="head_qa", watch_id="W2")]
    st = stages_for("head_qa", events)
    assert [s["state"] for s in st] == ["done", "done", "done", "current", "waiting", "waiting"]
    assert st[3]["count"] == {"done": 1, "of": 1}


def test_the_live_workflow_answers_first_then_runs_the_child(tmp_path):
    wf = live_workflow(settings(tmp_path))
    assert wf["pinData"] == {} and wf["nodes"][0]["parameters"]["path"] == "shotcheck-check"
    assert wf["connections"]["New check"]["main"][0][0]["node"] == "Reply with the run"
    assert wf["connections"]["Check one case"]["main"][1][0]["node"] == "If the child failed: fallback"


def test_recipe_file_text_reads_text_and_word_and_refuses_others():
    import io
    import zipfile

    import pytest

    from engine.live import LiveError, recipe_file_text

    assert "chicken" in recipe_file_text("r.txt", b"2 chicken breasts\n1 lemon")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", "<w:document><w:p><w:r><w:t>200 g green beans</w:t></w:r></w:p>"
                   "<w:p><w:r><w:t>Steam &amp; serve</w:t></w:r></w:p></w:document>")
    text = recipe_file_text("r.docx", buf.getvalue())
    assert "200 g green beans\n" in text and "Steam & serve" in text
    with pytest.raises(LiveError):
        recipe_file_text("r.png", b"\x89PNG....")
    with pytest.raises(LiveError):
        recipe_file_text("r.txt", b"")


def test_tidy_name_drops_country_codes_and_footnote_marks():
    from engine.live import tidy_name

    assert tidy_name("Ofenkartoffel DE | FR | BE") == "Ofenkartoffel"
    assert tidy_name("Knoblauchzehe ES") == "Knoblauchzehe"
    assert tidy_name("Demi-glace 10)") == "Demi-glace"
    assert tidy_name("Salz*") == "Salz"
    assert tidy_name("BBQ sauce") == "BBQ sauce"
    assert tidy_name("Pak Choi") == "Pak Choi"


def _live(tmp_path, **kw):
    from engine.live import LiveChecks

    make_test_set(tmp_path)
    s = settings(tmp_path)
    return LiveChecks(s, LLM(s, transport=FakeAll()), **kw)


def test_the_first_check_after_start_up_runs_once_even_when_it_fails(tmp_path):
    """create() used to queue the new check twice when no worker was running; a run that didn't end
    'done' then ran again, paid for twice."""
    runs = []

    def fallback(cid, why):
        runs.append(cid)
        live.store.save(cid, "status.json", {"status": "couldnt_check", "why": "a step failed twice"})

    live = _live(tmp_path, start_n8n=lambda cid: None, fallback=fallback)
    cid = live.create(RECIPE, photo_bytes())["case_id"]
    assert wait_done(live, cid)["state"] == "couldnt_check"
    time.sleep(0.3)
    assert runs == [cid]


def test_after_a_restart_a_check_n8n_is_still_running_is_waited_for_not_started_again(tmp_path, monkeypatch):
    import json
    import threading

    real_sleep = time.sleep
    monkeypatch.setattr(time, "sleep", lambda s: real_sleep(min(s, 0.02)))
    started = []
    live = _live(tmp_path, start_n8n=lambda cid: started.append(cid) or {"execution_id": "1"})
    (live.root / "cases.json").write_text(json.dumps({"cases": [{"case_id": "L001", "photo": "photo_live_001",
                                                                  "target_version": "live-L001", "title": "made-up"}]}))
    live.store.save("L001", "live.json", {"state": "running", "path": "head_qa", "n8n_execution": "7"})
    threading.Timer(0.2, lambda: live.store.save("L001", "status.json", {"status": "done"})).start()
    live.start()
    assert wait_done(live, "L001")["state"] == "done"
    assert started == [] and live.store.load("L001", "live.json")["n8n_execution"] == "7"
