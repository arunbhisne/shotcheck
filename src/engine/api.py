"""The local web service (FastAPI), reachable only from this computer (127.0.0.1).

The answer page (task 4) and the review page (task 6), with their data routes; the case
request, the Head QA's 8 tools (start_case runs every standard step), the steps after
the agent, and GET /tools/schema, the single source of the tool definitions.
"""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import re

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from .config import REPO_DIR, Settings, load_settings
from .core import CaseStore, TestSet, recipe_text, word_lists
from .live import RUN as LIVE_RUN, LiveChecks, LiveError, decode_image, read_pasted_recipe, recipe_file_text
from .trace import flag_crop

WEB_DIR = REPO_DIR / "web"


def _order_key(case_id: str) -> str:
    """A fixed shuffle, so planted cases are mixed in and the order is the same every time."""
    return hashlib.sha256(f"answer-order|{case_id}".encode()).hexdigest()


def create_app(settings: Settings | None = None, llm=None) -> FastAPI:
    s = settings or load_settings()
    ts = TestSet(s.test_set_dir)
    from .llm import LLM

    llm = llm or LLM(s)
    app = FastAPI(title="ShotCheck", docs_url=None, redoc_url=None)
    live = LiveChecks(s, llm)
    app.state.live = live

    def ts_for(run: str) -> TestSet:
        """The live checks are their own small test set; every other run uses the test set."""
        return live.ts if run == LIVE_RUN else ts
    answers_file = s.test_set_dir / "answers" / "answers.json"
    saving = threading.Lock()  # every read-change-write of a saved answer file holds it

    def write_json(p: Path, data: dict) -> None:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f".{p.name}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)

    def seconds_of(body: dict) -> float:
        try:
            return round(float(body.get("seconds") or 0), 1)
        except (TypeError, ValueError):
            return 0.0

    def load_answers() -> dict:
        return json.loads(answers_file.read_text(encoding="utf-8")) if answers_file.exists() else {"answers": {}}

    def save_answers(data: dict) -> None:
        write_json(answers_file, data)

    # ------------------------------------------------------------ pages

    @app.get("/", response_class=HTMLResponse)
    def home():
        return (WEB_DIR / "live.html").read_text(encoding="utf-8")

    @app.get("/checks/{case_id}", response_class=HTMLResponse)
    def check_page(case_id: str):
        return (WEB_DIR / "live.html").read_text(encoding="utf-8")

    @app.get("/answer", response_class=HTMLResponse)
    def answer_page():
        return (WEB_DIR / "answer.html").read_text(encoding="utf-8")

    @app.get("/review", response_class=HTMLResponse)
    def review_page():
        return (WEB_DIR / "review.html").read_text(encoding="utf-8")

    @app.get("/photo/{photo_id}")
    def photo(photo_id: str):
        if not photo_id.startswith("photo_") or "/" in photo_id or ".." in photo_id:
            raise HTTPException(404)
        p = (live.ts if photo_id.startswith("photo_live_") else ts).photo_path(photo_id)
        if not p.exists():
            raise HTTPException(404)
        return FileResponse(p, media_type="image/jpeg")

    # ------------------------------------------------------------ answer page data

    @app.get("/api/answer/cases")
    def answer_cases():
        wl = word_lists()
        done = load_answers()["answers"]
        out = []
        for c in sorted(ts.cases(), key=lambda c: _order_key(c["case_id"])):
            r = ts.recipe(c["target_version"])
            names = [i["name"] for i in r.get("ingredients", [])]
            out.append({
                "case_id": c["case_id"], "photo": c["photo"], "title": r.get("title", ""),
                "country": r.get("country", ""), "recipe_text": recipe_text(r), "recipe_english": r.get("english_for_reviewer", ""), "ingredients": names,
                "answered": c["case_id"] in done,
            })
        all_names = sorted({ing["en"][0] for ing in wl.ingredients.values()})
        return {"cases": out, "word_list_names": all_names}

    @app.get("/api/answer/{case_id}")
    def get_answer(case_id: str):
        return load_answers()["answers"].get(case_id) or {}

    @app.get("/api/lookup")
    def lookup(name: str):
        wl = word_lists()
        ids = wl.lookup(name)
        return {"ids": ids, "names": [wl.name(i) for i in ids]}

    @app.post("/api/answer/{case_id}")
    def post_answer(case_id: str, body: dict = Body(...)):
        wl = word_lists()
        try:
            ts.case(case_id)
        except KeyError:
            raise HTTPException(404, f"no case {case_id}")
        verdict = body.get("verdict")
        if verdict not in ("matches", "doesnt_match", "not_sure"):
            raise HTTPException(400, "verdict must be matches, doesnt_match or not_sure")
        problems = []
        for p in body.get("problems", []):
            text = str(p.get("ingredient", "")).strip()
            if not text:
                continue
            ids = wl.lookup(text)
            problems.append({"ingredient_text": text, "ingredient_id": ids[0] if ids else "other",
                             "kind": p.get("kind") if p.get("kind") in ("extra", "missing") else "extra",
                             "words": str(p.get("words", ""))[:300]})
        secs = seconds_of(body)
        with saving:
            data = load_answers()
            prev = data["answers"].get(case_id)
            # the first answer's time is the by-hand baseline; later edits are kept apart
            data["answers"][case_id] = {
                "verdict": verdict, "problems": problems, "note": str(body.get("note", ""))[:500],
                "seconds": prev["seconds"] if prev else secs,
                "edit_seconds": round(float(prev.get("edit_seconds", 0)) + secs, 1) if prev else 0.0,
                "first_at": prev.get("first_at", prev.get("at")) if prev else datetime.now(timezone.utc).isoformat(),
                "at": datetime.now(timezone.utc).isoformat(),
            }
            save_answers(data)
        return {"saved": True, "problems": problems}

    # ------------------------------------------------------------ review page data (task 6)

    rejected_file = s.private_dir / "review" / "rejected.json"

    def load_rejected() -> dict:
        return json.loads(rejected_file.read_text(encoding="utf-8")) if rejected_file.exists() else {"rejected": []}

    def review_file(run: str) -> Path:
        return s.runs_dir / run / "review.json"

    def load_review(run: str) -> dict:
        p = review_file(run)
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"decisions": {}}

    def safe_run(run: str) -> CaseStore:
        if "/" in run or ".." in run or not (s.runs_dir / run).is_dir():
            raise HTTPException(404, f"no run {run}")
        return CaseStore(s.runs_dir, run)

    @app.get("/api/review/runs")
    def review_runs():
        if not s.runs_dir.exists():
            return {"runs": []}
        return {"runs": sorted(p.name for p in s.runs_dir.iterdir() if p.is_dir())}

    def website_recipe(version_id: str) -> dict | None:
        """The recipe as scraped, with its reviewer English (made when the test set was built), lined up row by row."""
        try:
            r = ts.recipe(version_id)
        except (KeyError, FileNotFoundError):
            return None
        en = r.get("english_for_reviewer") or ""
        head, _, steps_en = en.partition("\nSteps:\n")
        ing_en = [ln[2:] for ln in head.split("Ingredients", 1)[-1].split("\n\n")[0].splitlines() if ln.startswith("- ")]
        pantry_en = next((ln.split(":", 1)[1].strip() for ln in head.splitlines() if ln.startswith("From your pantry")), "")
        step_en = re.findall(r"^\d+\. (.*)$", steps_en.split("\n\nAllergens")[0], re.M)
        servings = str(r.get("servings", ""))
        ings = []
        for i, g in enumerate(r.get("ingredients", [])):
            amount = (g.get("amounts_by_servings") or {}).get(servings) or " ".join(str(x) for x in (g.get("amount"), g.get("unit")) if x)
            ings.append({"de": f"{amount} {g['name']}".strip(), "en": ing_en[i] if i < len(ing_en) else ""})
        titles = r.get("step_titles") or []
        steps = [{"n": i + 1, "title": titles[i] if i < len(titles) else "", "de": s, "en": step_en[i] if i < len(step_en) else ""}
                 for i, s in enumerate(r.get("steps", []))]
        return {"title": r.get("title", ""), "title_en": en.split("\n", 1)[0], "servings": r.get("servings"),
                "page_url": r.get("page_url", ""), "ingredients": ings, "steps": steps,
                "pantry_de": ", ".join(r.get("pantry") or []), "pantry_en": pantry_en}

    def squash(text: str) -> str:
        return " ".join(re.sub(r"[^\w\s]", " ", str(text or "").lower()).split())

    def cite(flag: dict, rows: list[dict], recipe: dict | None) -> tuple[dict | None, list[int]]:
        """Which recipe line made ShotCheck expect this food, and every step that names it (German or English)."""
        steps = (recipe or {}).get("steps", [])
        row = next((r for r in rows if r.get("ingredient_id") == flag.get("ingredient_id")), None) if flag["kind"] == "missing" else None
        citation = None
        if row:
            q = squash(row.get("quote"))
            n = next((s["n"] for s in steps if q and q in squash(s["de"])), None)
            citation = {"quote": row.get("quote", ""), "step_n": n, "source": row.get("source", ""), "name_in_recipe": row.get("name_in_recipe", "")}
        words = {w for w in re.split(r"[\s,/()_-]+", f"{(row or {}).get('name_in_recipe', '')} {flag.get('recipe_line') or ''} "
                                                      f"{flag.get('ingredient', '')}".lower()) if len(w) >= 4}
        mentions = [s["n"] for s in steps if any(w in f"{s['de']} {s['en']}".lower() for w in words)]
        return citation, mentions

    def real_flag_items(store: CaseStore, run: str) -> dict:
        """Every confirmed flag on a real photo, both paths merged, asked once per food."""
        decisions = load_review(run)["decisions"]
        items, quiet = [], []
        for d in sorted(p for p in store.run_dir.iterdir() if p.is_dir()):
            cid = d.name
            case = store.load(cid, "case.json")
            if not case or case.get("planted") or not str(case.get("source") or "").startswith("inbox/"):
                continue
            merged: dict[str, dict] = {}
            for path in ("fixed", "head_qa"):
                for f in store.load(cid, f"flags.{path}.json") or []:
                    if f.get("status") != "flag":
                        continue
                    m = merged.setdefault(f["flag_key"], {"flag": f, "path": path, "raised_by": []})
                    m["raised_by"].append(path)
            if not merged:
                quiet.append(cid)
                continue
            sheet = store.load(cid, f"sheet.{case['target_version']}.json") or {}
            rows = [{k: r.get(k) for k in ("name_in_recipe", "kind", "looks_like", "visible")} for r in sheet.get("rows", [])]
            recipe = website_recipe(case["target_version"])
            case_file = store.load(cid, "case_file.md", "")
            for key, m in merged.items():
                crop = flag_crop(lambda rel: store.load(cid, rel), m["path"], m["flag"])
                citation, mentions = cite(m["flag"], sheet.get("rows", []), recipe)
                items.append({"case_id": cid, "photo": case["photo"], "target_version": case["target_version"],
                              "key": key, "chosen": m["path"], "raised_by": m["raised_by"], "flag": m["flag"],
                              "crop": crop, "recipe_rows": rows, "case_file": case_file,
                              "recipe": recipe, "citation": citation, "mentions": mentions,
                              "decision": decisions.get(f"{cid}/{key}")})
        return {"run": run, "items": items, "cases_without_flags": quiet}

    @app.get("/api/review/{run}/items")
    def review_items(run: str, real_flags: int = 0):
        store = safe_run(run)
        if real_flags:
            return real_flag_items(store, run)
        rejected = {(r["photo"], r["target_version"], r["flag_key"]) for r in load_rejected()["rejected"] if r.get("run") != run}
        decisions = load_review(run)["decisions"]
        items, quiet = [], []
        for d in sorted(p for p in store.run_dir.iterdir() if p.is_dir()):
            cid = d.name
            case = store.load(cid, "case.json")
            status = store.load(cid, "status.json", {})
            if not case:
                continue
            chosen = (store.load(cid, "choice.json") or {}).get("chosen", "fixed")
            flags = store.load(cid, f"flags.{chosen}.json")
            if status.get("status") == "couldnt_check":
                flags = [{"flag_id": "F0", "flag_key": "couldnt_check", "status": "unsure", "kind": "couldnt_check",
                          "ingredient": "the whole photo", "severity": None, "severity_reason": status.get("why", ""),
                          "edit_note": "", "sentence": "A core step failed twice; a person must look (never a pass).", "evidence_ids": []}]
            if not flags:
                quiet.append(cid)
                continue
            case_file = store.load(cid, "case_file.md", "")
            # grey lines (a look-alike not checked, a "no problem" the AI manager settled) are shown, never
            # counted: under each flag of the photo, and as their own card so a photo with only grey lines is seen too
            grey = [f for f in flags if f["status"] == "note"]
            for f in flags:
                key = (case["photo"], case["target_version"], f["flag_key"])
                if key in rejected:
                    continue
                crop = flag_crop(lambda rel: store.load(cid, rel), chosen, f)
                items.append({"case_id": cid, "photo": case["photo"], "target_version": case["target_version"],
                              "chosen": chosen, "flag": f, "crop": crop, "case_file": case_file, "grey": f["status"] == "note",
                              "notes": [g["sentence"] for g in grey if g is not f],
                              "decision": decisions.get(f"{cid}/{f['flag_id']}")})
        return {"run": run, "items": items, "cases_without_flags": quiet}

    @app.get("/api/trace/{run}/{case_id}")
    def trace_case(run: str, case_id: str, flag: str | None = None, path: str | None = None):
        """A case's timeline, or one flag followed back to the AI answers it stands on."""
        from .trace import explain, timeline

        store = safe_run(run)
        if "/" in case_id or ".." in case_id or not (store.run_dir / case_id).is_dir():
            raise HTTPException(404)
        if flag:
            return explain(store.run_dir / case_id, flag, path if path in ("fixed", "head_qa") else None)
        return {"events": timeline(store.run_dir / case_id)}

    @app.get("/evidence/{run}/{case_id}/{name}")
    def evidence_image(run: str, case_id: str, name: str):
        store = safe_run(run)
        if "/" in case_id or ".." in case_id or "/" in name or ".." in name or not name.endswith(".jpg"):
            raise HTTPException(404)
        p = store.run_dir / case_id / "evidence" / name
        if not p.exists():
            raise HTTPException(404)
        return FileResponse(p, media_type="image/jpeg")

    @app.post("/api/review/{run}/{case_id}/{flag_id}")
    def review_decide(run: str, case_id: str, flag_id: str, body: dict = Body(...)):
        store = safe_run(run)
        decision = body.get("decision")
        # "should_flag": a person says a grey line should have been a flag
        if decision not in ("approve", "reject", "not_sure", "should_flag"):
            raise HTTPException(400, "decision must be approve, reject, not_sure or should_flag")
        case = store.load(case_id, "case.json")
        if not case:
            raise HTTPException(404)
        k = f"{case_id}/{flag_id}"
        with saving:
            data = load_review(run)
            prev = data["decisions"].get(k)
            data["decisions"][k] = {"decision": decision, "note": str(body.get("note", "")).strip()[:4000],
                                    "seconds": prev["seconds"] if prev else seconds_of(body),
                                    "flag_key": body.get("flag_key", ""), "at": datetime.now(timezone.utc).isoformat()}
            write_json(review_file(run), data)
            rej = load_rejected()
            rej["rejected"] = [r for r in rej["rejected"] if not (r["run"] == run and r["case_id"] == case_id and r["flag_id"] == flag_id)]
            if decision == "reject":
                rej["rejected"].append({"run": run, "case_id": case_id, "flag_id": flag_id, "photo": case["photo"],
                                        "target_version": case["target_version"], "flag_key": body.get("flag_key", "")})
            write_json(rejected_file, rej)
        return {"saved": True}

    # ------------------------------------------------------------ the engine for n8n

    from . import fixed_path as fp
    from . import head_qa_tools as hq
    from .llm import BudgetStop, CouldntCheck

    RUN_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")

    def store_for(run: str) -> CaseStore:
        if not RUN_RE.match(run):
            raise HTTPException(400, "run IDs use letters, digits, - and _ only")
        return CaseStore(s.runs_dir, run)

    def case_for(run: str, cid: str) -> dict:
        try:
            return ts_for(run).case(cid)
        except KeyError:
            raise HTTPException(404, f"no case {cid}")

    def guarded(fn):
        try:
            return fn()
        except BudgetStop as e:
            return JSONResponse({"error": "money_stop", "detail": str(e)}, status_code=402)
        except CouldntCheck as e:
            return JSONResponse({"error": "couldnt_check", "detail": str(e)}, status_code=500)
        except FileNotFoundError as e:
            return JSONResponse({"error": "not_ready", "detail": str(e)}, status_code=409)

    @app.get("/health")
    def health():
        return {"ok": True, "spent_usd": round(llm.budget.spent(), 4), "limit_usd": llm.budget.limit}

    @app.get("/tools/schema")
    def tools_schema():
        return hq.tool_schema_document()

    @app.get("/runs/{run}/cases")
    def run_cases(run: str, only: str | None = None, as_: str | None = Query(None, alias="as"), mode: str = "typed"):
        store_for(run)
        ids = [c.strip() for c in only.split(",")] if only else None
        stop = llm.budget.spent() >= llm.budget.limit
        cases = [{"case_id": c["case_id"]} for c in ts_for(run).cases() if not ids or c["case_id"] in ids]
        if as_ == "items":  # one n8n item per case for the parent loop; none once the money stop tripped
            return [] if stop else [{"run": run, "case_id": c["case_id"], "mode": mode} for c in cases]
        return {"run": run, "cases": cases, "money_stop": stop}

    @app.get("/runs/{run}/status")
    def run_status(run: str):
        store_for(run)
        spent = llm.budget.spent()
        return {"money_stop": spent >= llm.budget.limit, "spent_usd": round(spent, 4), "limit_usd": llm.budget.limit}

    @app.get("/runs/{run}/cases/{cid}/request")
    def case_request(run: str, cid: str):
        """What the Head QA receives first: the case request, before any step has run."""
        store_for(run)
        c = case_for(run, cid)
        if llm.budget.spent() >= llm.budget.limit:
            return JSONResponse({"error": "money_stop"}, status_code=402)
        return {"case_id": c["case_id"], "trigger": c.get("trigger"), "target_version": c["target_version"],
                "compare_versions": c.get("compare_versions", []), "special_checks": c.get("special_checks", [])}

    case_locks: dict[tuple[str, str], threading.Lock] = {}
    locks_lock = threading.Lock()

    def case_lock(run: str, cid: str) -> threading.Lock:
        with locks_lock:
            return case_locks.setdefault((run, cid), threading.Lock())

    @app.post("/runs/{run}/cases/{cid}/tools/{tool}")
    def tool(run: str, cid: str, tool: str, body: dict = Body(default={})):
        st = store_for(run)
        case_for(run, cid)
        # one tool call per case at a time: each call loads the saved state, works, saves. Two at once both numbered
        # their evidence E2 and the later save wrote over the earlier. The state loads inside the
        # lock, so a waiting call sees the time left after the wait
        with case_lock(run, cid):
            # tool results, errors included, go back to the agent as normal answers it can act on
            return guarded(lambda: hq.HeadQASession(llm, st, cid, submit_mode=(body or {}).pop("mode", None), ts=ts_for(run)).call(tool, body or {}))

    @app.post("/runs/{run}/cases/{cid}/investigate_fixed")
    def c7(run: str, cid: str):
        st = store_for(run)
        case_for(run, cid)
        return guarded(lambda: hq.investigate_fixed_case(llm, st, cid, ts_for(run)))

    @app.post("/runs/{run}/cases/{cid}/choose")
    def c8(run: str, cid: str):
        st = store_for(run)
        return guarded(lambda: hq.choose(st, cid))

    @app.post("/runs/{run}/cases/{cid}/severity")
    def c9(run: str, cid: str):
        st = store_for(run)
        return guarded(lambda: hq.severity_both(st, cid))

    @app.post("/runs/{run}/cases/{cid}/case_file")
    def c10(run: str, cid: str, body: dict = Body(default={})):
        st = store_for(run)
        return guarded(lambda: hq.write_final_case_file(llm, st, cid, (body or {}).get("intermediate_steps")))

    @app.post("/runs/{run}/cases/{cid}/couldnt_check")
    def cerr(run: str, cid: str, body: dict = Body(default={})):
        st = store_for(run)
        return hq.mark_couldnt_check(st, cid, str((body or {}).get("why", "a core step failed in the workflow")))

    @app.post("/runs/{run}/cases/{cid}/finish_fallback")
    def p5(run: str, cid: str, body: dict = Body(default={})):
        st = store_for(run)
        return guarded(lambda: hq.finish_fallback(llm, st, cid, str((body or {}).get("why", "")), ts_for(run)))

    # ------------------------------------------------------------ try it: live checks

    def live_error(e: Exception):
        if isinstance(e, LiveError):
            return JSONResponse({"error": str(e)}, status_code=400)
        if isinstance(e, BudgetStop):
            return JSONResponse({"error": "ShotCheck has reached the money limit set for it, so it can't start a check. "
                                          "Raise SHOTCHECK_BUDGET_USD in the .env file to go on."}, status_code=402)
        import traceback

        traceback.print_exc()
        return JSONResponse({"error": "Something went wrong on ShotCheck's side. Try again in a minute; "
                                      "if it happens again, the engine's log has the details."}, status_code=500)

    def live_case(cid: str) -> dict:
        if not re.fullmatch(r"L\d{3,}", cid):
            raise HTTPException(404)
        try:
            return live.case(cid)
        except KeyError:
            raise HTTPException(404)

    @app.get("/api/checks")
    def live_checks():
        return {"checks": live.recent(), "n8n_up": live.n8n_up(), "typical": live.typical_minutes(),
                "model": s.model_vision, "inbox": str(live.inbox)}

    @app.post("/api/recipes/read")
    def live_read_recipe(body: dict = Body(...)):
        try:
            text = str(body.get("text", ""))
            if body.get("file"):
                text = recipe_file_text(str(body.get("name", "")), decode_image(str(body["file"])))
            return {"recipe": read_pasted_recipe(llm, text), "text": text}
        except Exception as e:
            return live_error(e)

    @app.post("/api/checks")
    def live_create(body: dict = Body(...)):
        """Start a check: {"recipe": {title, servings, ingredients: [{name, amount, unit}], steps, pantry}, "photo": a data URL
        or base64}, or {"recipe_text": "..."} to have the recipe read first. Returns the check and its page."""
        try:
            recipe = body.get("recipe") or read_pasted_recipe(llm, str(body.get("recipe_text", "")))
            case = live.create(recipe, decode_image(str(body.get("photo", ""))), source=str(body.get("source") or "page")[:20])
        except Exception as e:
            return live_error(e)
        return {"case_id": case["case_id"], "page": f"/checks/{case['case_id']}", "progress": f"/api/checks/{case['case_id']}/progress"}

    @app.get("/api/checks/{cid}/progress")
    def live_progress(cid: str):
        live_case(cid)
        return live.progress(cid)

    def crop_for(cid: str):
        def crop(chosen: str, f: dict) -> str | None:
            name = flag_crop(lambda rel: live.store.load(cid, rel), chosen, f)
            return f"/evidence/{LIVE_RUN}/{cid}/{Path(name).name}" if name else None
        return crop

    @app.get("/api/checks/{cid}/result")
    def live_result(cid: str):
        live_case(cid)
        out = live.result(cid, crop_for(cid))
        decisions = load_review(LIVE_RUN)["decisions"] if (s.runs_dir / LIVE_RUN).is_dir() else {}
        for f in out["flags"]:
            f["decision"] = (decisions.get(f"{cid}/{f['flag_id']}") or {}).get("decision")
        return out

    @app.get("/api/checks/{cid}/case-file")
    def live_case_file(cid: str):
        live_case(cid)
        p = live.store.run_dir / cid / "case_file.md"
        if not p.exists():
            raise HTTPException(404)
        return FileResponse(p, media_type="text/markdown", filename=f"shotcheck-{cid}.md")

    @app.post("/api/inbox/open")
    def live_open_inbox():
        import subprocess
        import sys

        live.inbox.mkdir(parents=True, exist_ok=True)
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(live.inbox)])
        return {"inbox": str(live.inbox)}

    return app


def app_factory() -> FastAPI:  # for `uvicorn engine.api:app_factory --factory`
    return create_app()


# ---------------------------------------------------------------- the n8n workflows, generated from the tool schema

import re as _re  # noqa: E402

from .config import HEAD_QA_LOCATION  # noqa: E402

CHILD_ID = "prcCheckOneCase1"
PARENT_ID = "prcPhotoCheck001"
LIVE_ID = "shotcheckLive0001"  # = live.LIVE_WORKFLOW_ID
AGENT_MAX_ITERATIONS = 40  # up to 32 investigation calls (BUDGET_CAP) + start + 2 submits + 1 final answer, with margin
# One case: Head QA's 420 s, then the rules path, the Rule Keeper and the case file. At 300 s, 9 cases of one test run were
# cut off after a full Head QA run and fell back
CHILD_TIMEOUT_S = 900
FALLBACK_TIMEOUT_MS = 900_000  # the rules path on a slow, fresh case
# n8n waits for a tool's answer as long as Head QA's whole time limit, plus 10 s: one case lost a 140-second plate
# search when n8n gave up at 120 s and Head QA retried. The time check still keeps checks inside the limit
TOOL_TIMEOUT_MS = 430_000
STEP_TIMEOUT_MS = 600_000  # the workflow's own steps; the rules path after a full Head QA run can take minutes


def _base(s: Settings) -> str:
    return f"http://{s.engine_host}:{s.engine_port}"


def _case_url(s: Settings, tail: str) -> str:
    # the run and case come from the workflow, never from the model: tools are bound to their case
    return "=" + _base(s) + "/runs/{{ $('Start').first().json.run }}/cases/{{ $('Start').first().json.case_id }}/" + tail


def _from_ai(name: str, spec: dict) -> str:
    desc = spec.get("description", "").replace("'", "’")
    return "={{ $fromAI('" + name + "', '" + desc + "', 'string') }}"


def tool_node(s: Settings, tool: dict, x: int, y: int) -> dict:
    props = tool["parameters"]["properties"]
    return {
        "id": f"tool-{tool['name']}", "name": tool["name"], "type": "n8n-nodes-base.httpRequestTool", "typeVersion": 4.5,
        "position": [x, y],
        "parameters": {
            "toolDescription": tool["description"], "method": "POST", "url": _case_url(s, f"tools/{tool['name']}"),
            "sendBody": True, "specifyBody": "keypair", "contentType": "json",
            "bodyParameters": {"parameters": [{"name": k, "value": _from_ai(k, v)} for k, v in props.items()]},
            "options": {"timeout": TOOL_TIMEOUT_MS},
        },
    }


def _http(name: str, url: str, x: int, y: int, method: str = "POST", body: str | None = None, on_error: bool = True) -> dict:
    p: dict = {"method": method, "url": url, "options": {"timeout": STEP_TIMEOUT_MS}}
    if body is not None:
        p.update(sendBody=True, specifyBody="json", jsonBody=body)
    n = {"id": f"n-{name.lower().replace(' ', '-')}", "name": name, "type": "n8n-nodes-base.httpRequest", "typeVersion": 4.5,
         "position": [x, y], "parameters": p}
    if on_error:
        n["onError"] = "continueErrorOutput"
    return n


# Google's shared capacity can answer 429 "too many requests" on any turn; n8n then retries the Head QA up to 4 times,
# 5 s apart (n8n's own upper limits). Only one test case failed this way, but it lost its Head QA for it. A retry
# after tool calls is safe: start_case returns the same brief, and the budget and evidence live in the engine
HEAD_QA_RETRY = {"retryOnFail": True, "maxTries": 5, "waitBetweenTries": 5000}


def child_workflow(s: Settings) -> dict:
    """The Head QA receives the case request first and starts the standard steps itself
    with start_case. If it errors or never submits, the fixed path starts the case itself."""
    from .head_qa_tools import PROMPT_VERSION, TOOL_SCHEMAS
    from .llm import load_prompt

    nodes = [
        {"id": "n-start", "name": "Start", "type": "n8n-nodes-base.executeWorkflowTrigger", "typeVersion": 1.1, "position": [0, 300],
         "parameters": {"workflowInputs": {"values": [{"name": "run"}, {"name": "case_id"}, {"name": "mode"}]}}},
        _http("Case request", _case_url(s, "request"), 220, 300, method="GET"),
        {"id": "n-head-qa", "name": "Head QA", "type": "@n8n/n8n-nodes-langchain.agent", "typeVersion": 3.1, "position": [480, 300],
         "onError": "continueRegularOutput", **HEAD_QA_RETRY,
         "parameters": {"promptType": "define", "text": "=Case request:\n{{ JSON.stringify($json) }}",
                        "options": {"systemMessage": load_prompt("head-qa", PROMPT_VERSION), "maxIterations": AGENT_MAX_ITERATIONS,
                                    "returnIntermediateSteps": True}}},
        {"id": "n-gemini", "name": "Gemini (Vertex)", "type": "@n8n/n8n-nodes-langchain.lmChatGoogleVertex", "typeVersion": 1,
         "position": [380, 560],
         "parameters": {"projectId": {"__rl": True, "mode": "id", "value": s.project}, "modelName": s.model_head_qa,
                        "location": HEAD_QA_LOCATION, "options": {}}},
        _http("Fixed path", _case_url(s, "investigate_fixed"), 860, 300, on_error=False),
        _http("Chooser", _case_url(s, "choose"), 1080, 300, on_error=False),
        _http("Rule Keeper", _case_url(s, "severity"), 1300, 300, on_error=False),
        _http("Case file", _case_url(s, "case_file"), 1520, 300,
              body="={{ JSON.stringify({ intermediate_steps: $('Head QA').first().json.intermediateSteps || null }) }}", on_error=False),
        _http("Couldn't check", _case_url(s, "couldnt_check"), 480, 560,
              body="={{ JSON.stringify({ why: 'the case request failed: ' + ($json.error?.message || 'see the engine log') }) }}", on_error=False),
    ]
    for i, t in enumerate(TOOL_SCHEMAS):
        nodes.append(tool_node(s, t, 420 + i * 150, 760))
    main = lambda a, b: {a: {"main": [[{"node": b, "type": "main", "index": 0}]]}}
    conn: dict = {}
    chain = ["Start", "Case request", "Head QA", "Fixed path", "Chooser", "Rule Keeper", "Case file"]
    for a, b in zip(chain, chain[1:]):
        conn.update(main(a, b))
    conn["Case request"]["main"].append([{"node": "Couldn't check", "type": "main", "index": 0}])  # the error output
    conn["Gemini (Vertex)"] = {"ai_languageModel": [[{"node": "Head QA", "type": "ai_languageModel", "index": 0}]]}
    for t in TOOL_SCHEMAS:
        conn[t["name"]] = {"ai_tool": [[{"node": "Head QA", "type": "ai_tool", "index": 0}]]}
    return {"id": CHILD_ID, "name": "check-one-case", "nodes": nodes, "connections": conn, "pinData": {},
            "settings": {"executionOrder": "v1", "executionTimeout": CHILD_TIMEOUT_S, "saveDataErrorExecution": "all",
                         "saveDataSuccessExecution": "all"}, "active": False}


def parent_workflow(s: Settings, run: str = "run-1", mode: str = "typed", only: str | None = None) -> dict:
    nodes = [
        {"id": "p-start", "name": "Start run", "type": "n8n-nodes-base.manualTrigger", "typeVersion": 1, "position": [0, 300], "parameters": {}},
        {"id": "p-cases", "name": "Cases", "type": "n8n-nodes-base.httpRequest", "typeVersion": 4.5, "position": [220, 300],
         "parameters": {"method": "GET", "url": f"{_base(s)}/runs/{run}/cases?as=items&mode={mode}" + (f"&only={only}" if only else ""),
                        "options": {}}},
        {"id": "p-loop", "name": "One case at a time", "type": "n8n-nodes-base.splitInBatches", "typeVersion": 3, "position": [440, 300],
         "parameters": {"batchSize": 1, "options": {}}},
        {"id": "p-child", "name": "Check one case", "type": "n8n-nodes-base.executeWorkflow", "typeVersion": 1.2, "position": [680, 380],
         "onError": "continueErrorOutput",
         "parameters": {"workflowId": {"__rl": True, "mode": "id", "value": CHILD_ID},
                        "workflowInputs": {"mappingMode": "defineBelow",
                                           "value": {"run": "={{ $json.run }}", "case_id": "={{ $json.case_id }}", "mode": "={{ $json.mode }}"},
                                           "schema": [{"id": k, "displayName": k, "type": "string", "required": False} for k in ("run", "case_id", "mode")]},
                        "options": {"waitForSubWorkflow": True}}},
        # the rules path finishes a case the Head QA couldn't, inside this one request; on fresh questions that took longer
        # than n8n's default wait, and one aborted request stopped the whole run after 20 of 104 cases
        {"id": "p-fallback", "name": "If the child failed: fallback", "type": "n8n-nodes-base.httpRequest", "typeVersion": 4.5,
         "position": [920, 520], "onError": "continueRegularOutput",
         "parameters": {"method": "POST",
                        "url": "=" + _base(s) + "/runs/{{ $('One case at a time').item.json.run }}/cases/{{ $('One case at a time').item.json.case_id }}/finish_fallback",
                        "sendBody": True, "specifyBody": "json",
                        "jsonBody": "={{ JSON.stringify({ why: 'child workflow failed or timed out: ' + ($json.error?.message || '') }) }}",
                        "options": {"timeout": FALLBACK_TIMEOUT_MS}}},
    ]
    conn = {
        "Start run": {"main": [[{"node": "Cases", "type": "main", "index": 0}]]},
        "Cases": {"main": [[{"node": "One case at a time", "type": "main", "index": 0}]]},
        "One case at a time": {"main": [[], [{"node": "Check one case", "type": "main", "index": 0}]]},
        "Check one case": {"main": [[{"node": "One case at a time", "type": "main", "index": 0}],
                                    [{"node": "If the child failed: fallback", "type": "main", "index": 0}]]},
        "If the child failed: fallback": {"main": [[{"node": "One case at a time", "type": "main", "index": 0}]]},
    }
    return {"id": PARENT_ID, "name": "photo-check", "nodes": nodes, "connections": conn, "pinData": {},
            "settings": {"executionOrder": "v1", "saveDataErrorExecution": "all"}, "active": False}


def live_workflow(s: Settings) -> dict:
    """One check on request. The engine posts {run, case_id} to the webhook; the workflow answers at once with its
    execution ID (the result page links to it), then runs the same child workflow as a test run, with the same fallback."""
    from .live import WEBHOOK_PATH

    start = "$('New check').first().json.body"
    nodes = [
        {"id": "l-hook", "name": "New check", "type": "n8n-nodes-base.webhook", "typeVersion": 2, "position": [0, 300],
         "webhookId": "5b0f6c1e-shotcheck-live-check", "parameters": {"httpMethod": "POST", "path": WEBHOOK_PATH,
                                                                       "responseMode": "responseNode", "options": {}}},
        {"id": "l-reply", "name": "Reply with the run", "type": "n8n-nodes-base.respondToWebhook", "typeVersion": 1.1,
         "position": [220, 300], "parameters": {"respondWith": "json",
                                                "responseBody": "={{ JSON.stringify({ execution_id: $execution.id, workflow_id: $workflow.id }) }}",
                                                "options": {}}},
        {"id": "l-child", "name": "Check one case", "type": "n8n-nodes-base.executeWorkflow", "typeVersion": 1.2, "position": [440, 300],
         "onError": "continueErrorOutput",
         "parameters": {"workflowId": {"__rl": True, "mode": "id", "value": CHILD_ID},
                        "workflowInputs": {"mappingMode": "defineBelow",
                                           "value": {"run": "={{ " + start + ".run }}", "case_id": "={{ " + start + ".case_id }}", "mode": "typed"},
                                           "schema": [{"id": k, "displayName": k, "type": "string", "required": False} for k in ("run", "case_id", "mode")]},
                        "options": {"waitForSubWorkflow": True}}},
        {"id": "l-fallback", "name": "If the child failed: fallback", "type": "n8n-nodes-base.httpRequest", "typeVersion": 4.5,
         "position": [680, 420], "onError": "continueRegularOutput",
         "parameters": {"method": "POST",
                        "url": "=" + _base(s) + "/runs/{{ " + start + ".run }}/cases/{{ " + start + ".case_id }}/finish_fallback",
                        "sendBody": True, "specifyBody": "json",
                        "jsonBody": "={{ JSON.stringify({ why: 'child workflow failed or timed out: ' + ($json.error?.message || '') }) }}",
                        "options": {"timeout": FALLBACK_TIMEOUT_MS}}},
    ]
    conn = {
        "New check": {"main": [[{"node": "Reply with the run", "type": "main", "index": 0}]]},
        "Reply with the run": {"main": [[{"node": "Check one case", "type": "main", "index": 0}]]},
        "Check one case": {"main": [[], [{"node": "If the child failed: fallback", "type": "main", "index": 0}]]},
    }
    return {"id": LIVE_ID, "name": "check-photo-live", "nodes": nodes, "connections": conn, "pinData": {},
            "settings": {"executionOrder": "v1", "saveDataErrorExecution": "all", "saveDataSuccessExecution": "all"}, "active": False}


_FROM_AI = _re.compile(r"\$fromAI\('([^']+)',\s*'([^']*)'")


def check_workflow(wf: dict, s: Settings) -> list[str]:
    """Compare an n8n child workflow (generated, or exported after edits) with the engine's tool schema."""
    from .head_qa_tools import BUDGET, PROMPT_VERSION, TOOL_SCHEMAS
    from .llm import load_prompt

    probs: list[str] = []
    tools = {n["name"]: n for n in wf.get("nodes", []) if n.get("type") == "n8n-nodes-base.httpRequestTool"}
    want = {t["name"]: t for t in TOOL_SCHEMAS}
    for name in sorted(set(want) - set(tools)):
        probs.append(f"tool node '{name}' is missing")
    for name in sorted(set(tools) - set(want)):
        probs.append(f"tool node '{name}' isn't one of the engine's tools")
    for name in sorted(set(want) & set(tools)):
        p, t = tools[name]["parameters"], want[name]
        if p.get("toolDescription") != t["description"]:
            probs.append(f"{name}: description differs from GET /tools/schema")
        if not str(p.get("url", "")).endswith(f"/tools/{name}"):
            probs.append(f"{name}: url doesn't end with /tools/{name}")
        if "$('Start').first().json.case_id" not in str(p.get("url", "")):
            probs.append(f"{name}: the case must come from the workflow, not the model")
        got = {m.group(1): m.group(2) for bp in p.get("bodyParameters", {}).get("parameters", []) for m in [_FROM_AI.search(str(bp.get("value", "")))] if m}
        exp = {k: v.get("description", "").replace("'", "’") for k, v in t["parameters"]["properties"].items()}
        if set(got) != set(exp):
            probs.append(f"{name}: parameters {sorted(got)} differ from {sorted(exp)}")
        else:
            for k in exp:
                if got[k] != exp[k]:
                    probs.append(f"{name}.{k}: parameter description differs")
        if int(p.get("options", {}).get("timeout") or 0) < BUDGET["seconds"] * 1000:
            probs.append(f"{name}: n8n's tool timeout must be at least Head QA's time limit ({BUDGET['seconds']} s), or a slow check is retried while it still runs")
        conn = wf.get("connections", {}).get(name, {}).get("ai_tool", [[]])
        if not any(c.get("node") == "Head QA" for c in conn[0]):
            probs.append(f"{name}: not connected to the Head QA as a tool")
    agent = next((n for n in wf.get("nodes", []) if n.get("type") == "@n8n/n8n-nodes-langchain.agent"), None)
    if agent is None:
        probs.append("no AI Agent node (the Head QA)")
    else:
        o = agent["parameters"].get("options", {})
        if o.get("maxIterations") != AGENT_MAX_ITERATIONS:
            probs.append(f"Head QA: max iterations should be {AGENT_MAX_ITERATIONS}")
        if not o.get("returnIntermediateSteps"):
            probs.append("Head QA: 'Return Intermediate Steps' must be on")
        if any(agent.get(k) != v for k, v in HEAD_QA_RETRY.items()):
            probs.append("Head QA: retry on fail must be on (5 tries, 5 s apart), or one busy answer from Google loses the Head QA")
        if o.get("systemMessage") != load_prompt("head-qa", PROMPT_VERSION):
            probs.append(f"Head QA: system message differs from prompts/head-qa.{PROMPT_VERSION}.md")
    if any(n.get("name") in ("Photo Prep", "Recipe Reader", "Photo Looker", "Comparer", "Case brief") for n in wf.get("nodes", [])):
        probs.append("the standard steps run inside start_case now; remove their separate nodes")
    if wf.get("settings", {}).get("executionTimeout") != CHILD_TIMEOUT_S:
        probs.append(f"workflow timeout should be {CHILD_TIMEOUT_S} s")
    if wf.get("pinData"):
        probs.append("pinned data must be empty before committing")
    return probs


def with_credential(wf: dict, cred: dict | None) -> dict:
    """An import-ready copy with the local n8n credential attached (kept out of the repo)."""
    import copy

    out = copy.deepcopy(wf)
    if cred:
        for n in out["nodes"]:
            if n["type"] == "@n8n/n8n-nodes-langchain.lmChatGoogleVertex":
                n["credentials"] = {"googleApi": {"id": cred["id"], "name": cred["name"]}}
    return out
