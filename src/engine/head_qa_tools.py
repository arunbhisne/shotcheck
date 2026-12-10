"""The Head QA's 9 tools, its budget and the verdict check.

The Head QA (an AI Agent node in n8n) receives each case first and never sees the
photo. It can only call these tools. The engine:
- runs every standard step in one tool, start_case, which must come first: until it has run,
  every other tool answers "start the case first". A second call returns the same brief and
  rebuilds nothing, so the watch list is seeded exactly once,
- binds every call to its case (the case ID is in the URL the workflow builds, never typed
  by the model),
- pre-loads every version 1 candidate and special check on the watch list and has no "remove" tool,
- enforces the budget (2 second opinions, 420 s, and zoom units and investigation calls that grow with the watch list: one check per item plus 2 spare, from 6 units and 14 calls up to 16 and 24),
  and refuses a check that can't finish before the time limit;
  submit_verdicts and its one fix are outside the budget, so the way out always works,
- checks the verdicts inside submit_verdicts, with one chance to fix them,
- logs every call with its reason, and estimates the agent's own model cost per turn.

TOOL_SCHEMAS is the single source of the 9 tool definitions: GET /tools/schema
serves it, the n8n tool nodes are generated from it, and `check-workflow` compares them.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import HEAD_QA_LOCATION, LOCATION_PRICE_FACTOR, PROMPTS_DIR
from .trace import on_manager
from .core import CaseStore, TestSet, word_lists
from .investigate import CaseContext, Investigation
from .llm import LLM, load_prompt
from .questions import (
    VERDICTS, WatchItem, add_focus, check_verdicts, sheet_diff, verdict_from_evidence,
)

BUDGET = {"tool_calls": 14, "zoom_units": 6, "second_opinions": 2, "settles": 4, "seconds": 420}  # the floor; 420 s since a full test run showed 240 s was too short
BUDGET_CAP = {"tool_calls": 32, "zoom_units": 16, "settles": 10}
# how long a check can take when nothing is cached (plate searches took 94 and 123 s). A check that
# can't finish before the time limit is refused at no cost, so Head QA keeps time to submit before n8n's cut-off.
SECONDS_NEEDED = {"zoom_check": 45, "hunt": 120, "second_opinion": 45, "settle": 60}
SUBMIT_RESERVE = 20  # a plate search stops starting new rounds this many seconds before the time limit, so Head QA can submit


def budget_for(watch: list[WatchItem]) -> dict:
    """Enough zoom units for one check of every watched item (a zoom on a photo item's own box costs 1;
    a missing or focus food may need a plate search, 2), plus 2 to spare, and tool calls to match.
    Never below BUDGET (small cases keep it), never above BUDGET_CAP. The time limit doesn't grow."""
    units = sum(1 if w.kind == "extra" else 2 for w in watch) + 2
    # one settle per watched item, so every unclear check can get one more look; tool calls to match
    return dict(BUDGET, zoom_units=min(BUDGET_CAP["zoom_units"], max(BUDGET["zoom_units"], units)),
                settles=min(BUDGET_CAP["settles"], max(BUDGET["settles"], len(watch))),
                tool_calls=min(BUDGET_CAP["tool_calls"], max(BUDGET["tool_calls"], 2 * len(watch) + 8)))
MAX_SUBMISSIONS = 2  # the first try plus one fix
CHARS_PER_TOKEN = 4  # the agreed rough rate for the agent's own turns [estimated]
PROMPT_VERSION = "v4"

REASON = {"type": "string", "description": "One short sentence saying why you make this call. A person reads it in the case file."}

TOOL_SCHEMAS: list[dict] = [
    {
        "name": "start_case",
        "description": "Start the case: runs every standard step (the recipe sheets, the photo-only look, linking photo items "
                       "to recipe foods, the watch list) and returns the case brief. Call it first; every other tool refuses "
                       "until it has run. Calling it again returns the same brief. Costs no budget.",
        "parameters": {"type": "object", "properties": {"reason": REASON}, "required": ["reason"]},
    },
    {
        "name": "get_sheet_diff",
        "description": "Compare two journey sheets (recipe versions named in the brief). Returns every ingredient whose "
                       "'visible' value, form or count differs, with both values; an ingredient in only one sheet shows 'absent' for the other.",
        "parameters": {"type": "object", "properties": {
            "a": {"type": "string", "description": "A version name from the brief, e.g. the target_version"},
            "b": {"type": "string", "description": "Another version name from the brief"},
            "reason": REASON}, "required": ["a", "b", "reason"]},
    },
    {
        "name": "lookup_ingredient",
        "description": "Turn a food name in any language, or a word from an edit note, into up to 3 ingredient IDs. Returns 'no match' if none.",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "description": "The name to look up, e.g. 'basil' or 'Rucola'"},
            "reason": REASON}, "required": ["name", "reason"]},
    },
    {
        "name": "add_focus_item",
        "description": "Add an ingredient to the watch list as a focus item (something a recent change touched). If it is already "
                       "watched, it is merged and the tool says into which item. Items can never be removed.",
        "parameters": {"type": "object", "properties": {
            "ingredient_id": {"type": "string", "description": "An ingredient ID exactly as a tool returned it"},
            "why": {"type": "string", "enum": ["edit_note", "sheet_diff", "other"],
                    "description": "Where the focus comes from: exactly one of edit_note, sheet_diff, other"},
            "reason": REASON}, "required": ["ingredient_id", "why", "reason"]},
    },
    {
        "name": "zoom_check",
        "description": "Look closer at one region for one watched item: a close-up is cut and a neutral question is asked twice "
                       "plus a decoy question. Returns the result for THAT watched item: problem_present, problem_absent, unsure, "
                       "unsure_waiting or no_conclusion ('this close-up doesn't show the ingredient'; it says nothing about the rest "
                       "of the plate). Costs 1 zoom unit.",
        "parameters": {"type": "object", "properties": {
            "watch_id": {"type": "string", "description": "The watched item, e.g. W1"},
            "region": {"type": "string", "description": "'item:<n>' for a blind-look item, or a box '[y_min, x_min, y_max, x_max]' on a 0-1000 scale"},
            "reason": REASON}, "required": ["watch_id", "region", "reason"]},
    },
    {
        "name": "hunt",
        "description": "Search the whole plate tile by tile for a watched ingredient that has no blind-look box (a missing "
                       "candidate or a focus item). Returns is_there, not_found or unsure, mapped to problem_present or "
                       "problem_absent for that item. Only a hunt can show that an ingredient is NOT on the plate. Costs 2 zoom units.",
        "parameters": {"type": "object", "properties": {
            "watch_id": {"type": "string", "description": "The watched item, e.g. W2"},
            "reason": REASON}, "required": ["watch_id", "reason"]},
    },
    {
        "name": "second_opinion",
        "description": "Ask again on an earlier zoom that is 'unsure_waiting' (one definite answer, one can't tell), or on a hunt "
                       "that found a MAIN ingredient 'not_found'. Returns the new evidence and result. Costs 1 second opinion.",
        "parameters": {"type": "object", "properties": {
            "evidence_id": {"type": "string", "description": "The evidence to re-ask, e.g. E2"},
            "reason": REASON}, "required": ["evidence_id", "reason"]},
    },
    {
        "name": "settle",
        "description": "Settle a check that ended 'unsure' or 'unsure_waiting' (the answers disagreed): one more look, then "
                       "the majority of all its answers decides (at least 2 one way, and more than the other way). Returns "
                       "the new evidence: problem_present or problem_absent when settled, 'unsure' when it is still a tie (a "
                       "person decides). A person sees every item you settle. Refused when a trick option said 'yes'. Costs 1 settle.",
        "parameters": {"type": "object", "properties": {
            "evidence_id": {"type": "string", "description": "The unclear evidence to settle, e.g. E3"},
            "reason": REASON}, "required": ["evidence_id", "reason"]},
    },
    {
        "name": "submit_verdicts",
        "description": "End the investigation with one verdict for every watched item: confirmed, dropped, unsure or "
                       "couldnt_check, with the evidence IDs and one plain sentence. The engine checks them; if it sends back "
                       "problems, fix them and submit once more. Always works, even when the budget is used up.",
        "parameters": {"type": "object", "properties": {
            "verdicts": {"type": "string", "description": "A JSON list: [{\"watch_id\": \"W1\", \"verdict\": \"confirmed\", "
                                                           "\"evidence_ids\": [\"E1\"], \"sentence\": \"...\"}, ...]"},
            "reason": REASON}, "required": ["verdicts", "reason"]},
    },
]
TOOL_NAMES = [t["name"] for t in TOOL_SCHEMAS]


def tool_schema_document() -> dict:
    return {"version": PROMPT_VERSION, "tools": TOOL_SCHEMAS, "budget": BUDGET}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class HeadQASession:
    """One case's Head QA investigation. State lives on disk in the case folder, so every
    tool call (a separate web request from n8n) continues the same investigation."""

    def __init__(self, llm: LLM, store: CaseStore, case_id: str, submit_mode: str | None = None, ts: TestSet | None = None):
        self.llm = llm
        self.store = store
        self.case_id = case_id
        self.ts = ts
        self.dir = store.case_dir(case_id)
        st = store.load(case_id, "head_qa_state.json")
        if st is None:
            st = {"started": None, "case_started": False, "used": {"tool_calls": 0, "zoom_units": 0, "second_opinions": 0},
                  "submissions": 0, "status": "open", "submit_mode": submit_mode or "typed", "watch": [], "rejections": [],
                  "inv": {"calls": 0, "cache_hits": 0, "cost_usd": 0.0, "seconds": 0.0},
                  "agent": {"turns": 0, "input_chars": 0, "output_chars": 0, "cost_usd": 0.0}, "transcript_chars": 0}
        if submit_mode:
            st["submit_mode"] = submit_mode
        if not st.get("brief_chars"):
            # what every turn re-sends before the conversation: the system prompt, the tool definitions and the
            # case request (about 300 characters). The brief itself comes back as start_case's result, in the transcript.
            st["brief_chars"] = len(load_prompt("head-qa", PROMPT_VERSION)) + len(json.dumps(TOOL_SCHEMAS)) + 300
        self.st = st
        self.watch = [WatchItem.from_dict(w) for w in st["watch"]]
        self.inv = None
        if st.get("case_started", True):  # a state saved before start_case existed counts as started
            self._load_case()

    def _load_case(self) -> None:
        """The standard steps' results, read back from the case folder."""
        self.case = self.store.load(self.case_id, "case.json")
        self.look = self.store.load(self.case_id, "blind_look.json")
        self.cands = self.store.load(self.case_id, "candidates.json")
        if self.case is None or self.look is None or self.cands is None:
            raise FileNotFoundError(f"case {self.case_id}: the standard steps haven't finished")
        self.versions = [self.case["target_version"]] + list(self.case.get("compare_versions", []))
        self.sheets = {v: self.store.load(self.case_id, f"sheet.{v}.json") for v in self.versions}
        self.target = self.sheets[self.case["target_version"]]
        ev = [json.loads(p.read_text()) for p in sorted((self.dir / "evidence").glob("head_qa.E*.json"),
                                                       key=lambda p: int(p.stem.split(".E")[1]))] if (self.dir / "evidence").exists() else []
        st = self.st
        ctx = CaseContext(self.case_id, Path(self.case.get("photo_path") or ""), self.target, self.look, self.cands, self.dir)
        self.inv = Investigation(self.llm, ctx, "head_qa", evidence=ev, calls=st["inv"]["calls"], cache_hits=st["inv"]["cache_hits"],
                                 cost_usd=st["inv"]["cost_usd"], seconds=st["inv"]["seconds"])

    # ------------------------------------------------------------ state

    def save(self) -> None:
        self.st["watch"] = [w.to_dict() for w in self.watch]
        if self.inv is not None:
            self.st["inv"] = self.inv.totals()
        self.store.save(self.case_id, "head_qa_state.json", self.st)
        self.store.save(self.case_id, "watch_list.head_qa.json", self.st["watch"])

    def _log(self, tool: str, args: dict, result: dict, charged: dict) -> None:
        rec = {"at": _now(), "tool": tool, "reason": args.get("reason", ""),
               "args": {k: v for k, v in args.items() if k != "reason"}, "result": result, "charged": charged,
               "budget_left": self.budget_left()}
        with (self.dir / "tool_calls.jsonl").open("a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        on_manager(self.dir, rec)  # the case's timeline

    def budget_left(self) -> dict:
        u = self.st["used"]
        b = self.st.get("budget") or BUDGET  # a state saved by an older version has the fixed budget
        elapsed = time.time() - self.st["started"] if self.st["started"] else 0.0
        return {"tool_calls_left": b["tool_calls"] - u["tool_calls"], "zoom_units_left": b["zoom_units"] - u["zoom_units"],
                "second_opinions_left": b["second_opinions"] - u["second_opinions"],
                "settles_left": b.get("settles", 0) - u.get("settles", 0),
                "seconds_left": max(0, round(b["seconds"] - elapsed))}

    # ------------------------------------------------------------ the brief (the agent's first message)

    def _start_case(self) -> dict:
        """Run every standard step once. A second call returns the saved brief."""
        if self.st.get("case_started", True):
            b = self.store.load(self.case_id, "brief.json") or self.brief()
            return {**b, "note": "the case was already started; this is the same brief, and nothing was rebuilt"}
        if self.ts is None:
            raise RuntimeError("start_case needs the test set")
        try:
            core_steps(self.llm, self.ts, self.ts.case(self.case_id), self.store)
        except CouldntCheck as e:
            self.st["status"] = "couldnt_check"
            self.st["fail_reason"] = f"a standard step failed: {e}"
            return {"error": f"this case can't be checked: a standard step failed ({e}). Reply with one short line and stop."}
        self.st["case_started"] = True
        self.st["watch"] = self.store.load(self.case_id, "watch_list.json", [])  # seeded once, from code
        self.watch = [WatchItem.from_dict(w) for w in self.st["watch"]]
        self.st["budget"] = budget_for(self.watch)
        self._load_case()
        return self.brief()

    def brief(self) -> dict:
        if self.st["started"] is None:
            self.st["started"] = time.time()
        pw = self.case.get("paperwork", {})
        target_recipe_country = self.target.get("country") or self.case.get("recipe_country")
        sheet = [{k: r.get(k) for k in ("ingredient_id", "main", "visible", "where", "form", "looks_like", "source", "quote")}
                 for r in self.target.get("rows", [])]
        kinds = {v["n"]: v["kind"] for v in self.look.get("vessels", [])}
        look = [{"item_n": i["item_n"], "description": i["description"], "name": i["name"], "could_also_be": i["could_also_be"],
                 "family": i["family"], "vessel": kinds.get(i.get("vessel")), "where": i["where"], "box": i["box"],
                 "unclear_because": i["unclear_because"]} for i in self.look.get("items", [])]
        links = [{k: v for k, v in l.items() if v not in (None, "")} for l in self.cands.get("links", [])]
        vessels = [{"n": v["n"], "kind": v["kind"]} for v in self.look.get("vessels", [])]
        watch = []
        for w in self.watch:
            d = {"watch_id": w.watch_id, "from": w.origin, "kind": w.kind}
            if w.kind == "extra":
                d.update(item_n=w.item_n, maybe=w.maybe[:8])
            elif w.origin == "special_check":
                d.update(ingredient_id=w.ingredient_id, side=w.side)
            else:
                d.update(ingredient_id=w.ingredient_id, main=w.main)
                if w.region_item:
                    d["could_be_item"] = w.region_item
            watch.append(d)
        b = {"case_id": self.case_id, "trigger": self.case.get("trigger"),
             "paperwork": {"photo_country": pw.get("country"), "recipe_country": target_recipe_country,
                           "year": pw.get("year"), "edit_note": pw.get("edit_note")},
             "target_version": self.case["target_version"], "compare_versions": self.case.get("compare_versions", []),
             "special_checks": self.case.get("special_checks", []),
             "special_checks_not_understood": self.cands.get("special_unmapped", []),
             "sheet": sheet, "vessels": vessels, "blind_look": look, "links": links, "watch_list": watch, "budget": self.budget_left(),
             "submit_mode": self.st["submit_mode"]}
        self.save()
        self.store.save(self.case_id, "brief.json", b)
        return b

    # ------------------------------------------------------------ the agent's own cost [estimated]

    def _count_turn(self, args: dict, result: dict) -> None:
        """Each tool call is one agent turn, which re-sends the whole conversation so far."""
        a = self.st["agent"]
        turn_in = self.st.get("brief_chars", 0) + self.st["transcript_chars"]
        turn_out = len(json.dumps(args))
        self.st["transcript_chars"] += turn_out + len(json.dumps(result))
        self._charge_agent(turn_in, turn_out)

    def _charge_agent(self, chars_in: int, chars_out: int) -> None:
        a = self.st["agent"]
        prices = self.llm.settings.prices
        # an unpriced model is charged at the dearest known price, so the money stop errs on the safe side
        p = prices.get(self.llm.settings.model_head_qa) or max(prices.values(), key=lambda x: x["input"] + x["output"])
        factor = LOCATION_PRICE_FACTOR.get(HEAD_QA_LOCATION, 1.1)  # the agent's model runs on the US endpoint
        cost = factor * (chars_in / CHARS_PER_TOKEN * p["input"] + chars_out / CHARS_PER_TOKEN * p["output"]) / 1e6
        a["turns"] += 1
        a["input_chars"] += chars_in
        a["output_chars"] += chars_out
        a["cost_usd"] += cost
        # counted against the $10 stop, labelled as an estimate
        self.llm.budget.settle(0.0, {"at": _now(), "call_id": f"head_qa_turn-{self.case_id}-{a['turns']}", "purpose": "head_qa_turn",
                                     "model": self.llm.settings.model_head_qa, "estimated": True, "cost_usd": cost,
                                     "chars_in": chars_in, "chars_out": chars_out})

    def count_final_answer(self, chars_out: int = 200) -> None:
        """The agent's last turn (its text answer after submit_verdicts) is invisible to the engine."""
        self._charge_agent(self.st.get("brief_chars", 0) + self.st["transcript_chars"], chars_out)
        self.save()

    # ------------------------------------------------------------ calling a tool

    def call(self, tool: str, args: dict) -> dict:
        if tool not in TOOL_NAMES:
            return {"error": f"unknown tool {tool!r}; the tools are {', '.join(TOOL_NAMES)}"}
        if self.st["status"] != "open":
            res = {"error": f"the investigation is closed ({self.st['status']}); no more calls"}
            self._log(tool, args, res, {})
            return res
        if not str(args.get("reason", "")).strip():
            res = {"error": "every tool call needs a 'reason': one short sentence saying why"}
            self._log(tool, args, res, {})
            return res
        if tool == "start_case":
            res = self._start_case()
            self._count_turn(args, res)
            self._log(tool, args, {"result": res.get("error") or "brief returned"}, {})
            self.save()
            return res
        if not self.st.get("case_started", True):
            res = {"error": "start the case first: call start_case. No other tool works before it, submit_verdicts included."}
            self._log(tool, args, res, {})
            self.st["fail_reason"] = f"the Head QA called {tool} before start_case"
            self.save()
            return res
        if tool == "submit_verdicts":
            res = self._submit(args)
            self._count_turn(args, res)
            self._log(tool, args, res, {})
            self.save()
            return res
        if self.llm.budget.spent() >= self.llm.budget.limit:
            res = {"error": "money stop: the run's AI spend reached its limit. Submit now; items you couldn't investigate are 'unsure'.",
                   "money_stop": True}
            self._log(tool, args, res, {})
            return res
        left = self.budget_left()
        if left["seconds_left"] <= 0 or left["tool_calls_left"] <= 0:
            res = {"budget": "used up", "message": "Budget used up, submit now. Items you couldn't investigate are 'unsure'.",
                   "budget_left": left}
            self._log(tool, args, res, {})
            return res
        need = SECONDS_NEEDED.get(tool, 0)
        if need and left["seconds_left"] < need:
            res = {"budget": "time", "message": f"Not enough time left for {tool} (it can take {need} s; {left['seconds_left']} s left). "
                                                "Submit now. Items you couldn't investigate are 'unsure'.", "budget_left": left}
            self._log(tool, args, res, {})
            return res
        res, charged = getattr(self, f"_t_{tool}")(args)
        if charged:
            for k, v in charged.items():
                self.st["used"][k] = self.st["used"].get(k, 0) + v
            res["budget_left"] = self.budget_left()
        self._count_turn(args, res)
        self._log(tool, args, res, charged)
        self.save()
        return res

    def _watch(self, wid: str) -> WatchItem | None:
        return next((w for w in self.watch if w.watch_id == wid), None)

    # ------------------------------------------------------------ the tools

    def _t_get_sheet_diff(self, a: dict):
        x, y = a.get("a"), a.get("b")
        if x not in self.sheets or y not in self.sheets:
            return {"error": f"versions must be from the brief: {', '.join(self.versions)}"}, {}
        return {"a": x, "b": y, "differences": sheet_diff(self.sheets[x], self.sheets[y])}, {"tool_calls": 1}

    def _t_lookup_ingredient(self, a: dict):
        wl = word_lists()
        ids = wl.lookup(str(a.get("name", "")), limit=3)
        if not ids:
            return {"result": "no match"}, {"tool_calls": 1}
        return {"matches": [{"ingredient_id": i, "name": wl.name(i), "class": wl.class_of(i)} for i in ids]}, {"tool_calls": 1}

    def _t_add_focus_item(self, a: dict):
        why = a.get("why")
        if why not in ("edit_note", "sheet_diff", "other"):
            return {"error": "why must be edit_note, sheet_diff or other"}, {}
        r = add_focus(self.watch, self.target, str(a.get("ingredient_id", "")), why, a.get("reason", ""))
        if r["result"] == "unknown_ingredient":
            return {"error": r["message"]}, {}
        self.st["budget"] = budget_for(self.watch)  # the budget grows with the watch list, up to the cap
        return r, {"tool_calls": 1}

    def _t_zoom_check(self, a: dict):
        w = self._watch(str(a.get("watch_id", "")))
        if w is None:
            return {"error": f"no watched item {a.get('watch_id')!r}; the watch list is {', '.join(x.watch_id for x in self.watch)}"}, {}
        if self.budget_left()["zoom_units_left"] < 1:
            return {"budget": "used up", "message": "No zoom units left. Submit now."}, {}
        rec = self.inv.zoom_check(w, a.get("region"))
        if "error" in rec:
            return {"error": rec["error"]}, {}
        return self._summary(rec), {"tool_calls": 1, "zoom_units": 1}

    def _t_hunt(self, a: dict):
        w = self._watch(str(a.get("watch_id", "")))
        if w is None:
            return {"error": f"no watched item {a.get('watch_id')!r}"}, {}
        if self.budget_left()["zoom_units_left"] < 2:
            return {"budget": "used up", "message": "A hunt needs 2 zoom units and there aren't enough left. Submit now."}, {}
        b = self.st.get("budget") or BUDGET
        rec = self.inv.hunt(w, deadline=self.st["started"] + b["seconds"] - SUBMIT_RESERVE)
        if "error" in rec:
            return {"error": rec["error"]}, {}
        return self._summary(rec), {"tool_calls": 1, "zoom_units": 2}

    def _t_second_opinion(self, a: dict):
        eid = str(a.get("evidence_id", ""))
        old = next((e for e in self.inv.evidence if e["evidence_id"] == eid), None)
        if old is None:
            return {"error": f"there is no evidence {eid}"}, {}
        if self.budget_left()["second_opinions_left"] < 1:
            return {"budget": "used up", "message": "No second opinions left."}, {}
        w = next((x for x in self.watch if x.key == old["watch_key"]), None)
        rec = self.inv.second_opinion(w, eid)
        if "error" in rec:
            return {"error": rec["error"]}, {}
        return self._summary(rec), {"tool_calls": 1, "second_opinions": 1}

    def _t_settle(self, a: dict):
        eid = str(a.get("evidence_id", ""))
        old = next((e for e in self.inv.evidence if e["evidence_id"] == eid), None)
        if old is None:
            return {"error": f"there is no evidence {eid}"}, {}
        if self.budget_left()["settles_left"] < 1:
            return {"budget": "used up", "message": "No settles left. Submit; unclear items are 'unsure'."}, {}
        w = next((x for x in self.watch if x.key == old["watch_key"]), None)
        rec = self.inv.settle(w, eid)
        if "error" in rec:
            return {"error": rec["error"]}, {}
        out = self._summary(rec)
        out["settled"] = rec.get("settled")
        return out, {"tool_calls": 1, "settles": 1}

    def _summary(self, rec: dict) -> dict:
        wl = word_lists()
        name = lambda x: x if x in (None, "none_of_these", "cant_tell") else wl.name(x)
        out = {"evidence_id": rec["evidence_id"], "watch_id": rec["watch_id"], "type": rec["type"], "result": rec["result"],
               "reading": rec.get("reading")}
        if rec["type"] in ("zoom", "second_opinion_zoom"):
            out.update(own_box=rec.get("own_box"), answers=[name(x) for x in rec.get("answers", [])],
                       answer_ids=rec.get("answers", []), decoys_clean=rec.get("decoys_clean"), what_i_see=rec.get("what_i_see"))
            if rec["result"] == "no_conclusion":
                out["note"] = "This close-up doesn't show the ingredient. It says nothing about the rest of the plate; use hunt for that."
            rf = rec.get("recipe_first")
            if rf:  # recipe first: the answer named a food the recipe doesn't allow, so it was set against the recipe's own food
                said = ", ".join(name(x) for x in rf.get("answers", [])) or "no answer"
                out["recipe_first"] = (f"asked twice whether it is the recipe's {wl.name(rf['row'])}, as the sheet describes it, "
                                       f"or {wl.name(rf['food'])}: {said}")
            if rec.get("note"):
                out["note"] = rec["note"]
        else:
            out.update(pass1=rec.get("pass1"), pass2=rec.get("pass2"), followup=rec.get("followup"), decoys_clean=rec.get("decoys_clean"))
        if rec.get("stopped_for_time"):
            out["note"] = ("This search stopped early: your time is nearly out, so it didn't finish its rounds. Its answer "
                           "is 'unsure'. Submit now.")
        if rec["result"] == "couldnt_check":
            out["error"] = rec.get("error", "a tool failed")
        if rec.get("replaces"):
            out["replaces"] = rec["replaces"]
        return out

    def _submit(self, a: dict) -> dict:
        raw = a.get("verdicts")
        try:
            verdicts = json.loads(raw) if isinstance(raw, str) else raw
        except json.JSONDecodeError as e:
            verdicts = None
            problems = [f"'verdicts' must be a JSON list: {e}"]
        else:
            problems = []
        if verdicts is not None and not isinstance(verdicts, list):
            problems = ["'verdicts' must be a JSON list of {watch_id, verdict, evidence_ids, sentence}"]
            verdicts = None
        if verdicts is not None:
            if self.st["submit_mode"] == "derived":
                verdicts, problems = self._derive(verdicts)
            else:
                problems = check_verdicts(self.watch, self.inv.evidence, verdicts)
        self.st["submissions"] += 1
        if not problems:
            self.st["status"] = "accepted"
            final = []
            for v in verdicts:
                w = self._watch(v["watch_id"])
                final.append({"watch_id": w.watch_id, "watch_key": w.key, "verdict": v["verdict"],
                              "evidence_ids": list(v.get("evidence_ids") or []), "sentence": v.get("sentence", "")})
            self.store.save(self.case_id, "verdicts.head_qa.json", final)
            return {"result": "accepted", "message": "Verdicts accepted. You're done: reply with one short line and stop."}
        self.st["rejections"].append({"submission": self.st["submissions"], "problems": problems})
        if self.st["submissions"] >= MAX_SUBMISSIONS:
            self.st["status"] = "head_qa_failed"
            self.st["fail_reason"] = "second submission still invalid"
            return {"result": "rejected", "problems": problems, "message": "Still invalid after the fix. The rule-based verdicts will be used."}
        return {"result": "rejected", "problems": problems, "message": "Fix these and call submit_verdicts once more."}

    def _derive(self, given: list) -> tuple[list[dict], list[str]]:
        """The other way to reach verdicts: the engine sets each verdict from the evidence; the agent writes
        one sentence per item and may only lower a verdict to 'unsure'."""
        problems, out = [], []
        by = {v.get("watch_id"): v for v in given if isinstance(v, dict)}
        for w in self.watch:
            v = by.get(w.watch_id)
            if v is None:
                problems.append(f"{w.watch_id}: no entry (every watched item needs a sentence)")
                continue
            if not str(v.get("sentence", "")).strip():
                problems.append(f"{w.watch_id}: add one plain sentence a person can read")
            verdict, ids = verdict_from_evidence(w, self.inv.evidence)
            if v.get("verdict") == "unsure":
                verdict = "unsure"
            out.append({"watch_id": w.watch_id, "verdict": verdict, "evidence_ids": ids, "sentence": v.get("sentence", "")})
        return out, problems

    # ------------------------------------------------------------ for the chooser and the case file

    def tool_log(self) -> list[dict]:
        p = self.dir / "tool_calls.jsonl"
        if not p.exists():
            return []
        out = []
        for line in p.read_text().splitlines():
            r = json.loads(line)
            res = r["result"]
            summ = res.get("error") or res.get("message") or res.get("result") or ""
            if "differences" in res:
                summ = f"{len(res['differences'])} differences: " + ", ".join(d["ingredient_id"] for d in res["differences"])
            if "matches" in res:
                summ = ", ".join(m["ingredient_id"] for m in res["matches"])
            if "evidence_id" in res:
                summ = f"{res['evidence_id']}: {res['result']}" + (f" (answers {res.get('answers')})" if res.get("answers") else "")
            if res.get("problems"):
                summ += " — " + "; ".join(res["problems"])
            out.append({"tool": f"{r['tool']}({', '.join(f'{k}={v}' for k, v in r['args'].items() if k != 'verdicts')})",
                        "reason": r["reason"], "summary": summ})
        return out


# ---------------------------------------------------------------- after the agent

from .fixed_path import core_steps, finish_fixed, load_core, previous_sheet  # noqa: E402
from .llm import BudgetStop, CouldntCheck  # noqa: E402
from .fixed_path import with_look_flags  # noqa: E402
from .looks import look_notes  # noqa: E402
from .rules import link_notes, rule_keeper, write_case_file  # noqa: E402


def head_qa_status(store: CaseStore, case_id: str) -> tuple[str, str]:
    """('accepted', '') or ('failed', why)."""
    st = store.load(case_id, "head_qa_state.json")
    if st is None:
        why = (store.load(case_id, "fallback_why.json", {}) or {}).get("why")  # the workflow's own reason, if it sent one
        return "failed", "the Head QA never started (" + (why or "the agent errored before its first tool call") + ")"
    if st["status"] == "accepted":
        return "accepted", ""
    if not st.get("case_started", True):
        return "failed", st.get("fail_reason") or "the Head QA never called start_case"
    if st["status"] == "head_qa_failed":
        return "failed", st.get("fail_reason", "invalid verdicts")
    return "failed", st.get("fail_reason") or "the agent never called submit_verdicts (error, timeout or a text reply)"


def ensure_core(llm: LLM, store: CaseStore, case_id: str, ts: TestSet | None) -> dict:
    """The standard steps' results; if the Head QA never started the case, the fixed path starts
    it itself, from the same answer cache. Raises CouldntCheck if a step fails."""
    try:
        return load_core(store, case_id)
    except CouldntCheck:
        if ts is None:
            raise
        return core_steps(llm, ts, ts.case(case_id), store)


def investigate_fixed_case(llm: LLM, store: CaseStore, case_id: str, ts: TestSet | None = None) -> dict:
    """C7: the Fixed-path Investigator, after the Head QA, sharing the answer cache."""
    core = ensure_core(llm, store, case_id, ts)
    res = finish_fixed(llm, core["case"], core, store)
    return {"verdicts": res["verdicts"], "flags": len(res["flags"])}


def choose(store: CaseStore, case_id: str) -> dict:
    """C8: the Head QA's verdicts if accepted, else the fixed path's, labelled."""
    status, why = head_qa_status(store, case_id)
    if status == "accepted":
        out = {"chosen": "head_qa", "why": "the Head QA's verdicts were accepted by the verdict check"}
    else:
        if store.load(case_id, "verdicts.fixed.json") is None:
            raise CouldntCheck("no fixed-path verdicts to fall back on")
        out = {"chosen": "fixed", "why": f"Head QA failed: {why}; rule-based verdicts used"}
    store.save(case_id, "choice.json", out)
    return out


def head_qa_record(store: CaseStore, case_id: str) -> tuple[list[dict], list[dict]]:
    """The Head QA's verdicts and evidence, with every item it never investigated (verdict unsure,
    no evidence: time or budget ran out) taking the rules path's verdict for the same watched item.
    The rules path checked every item from the same answer cache, so a checked answer
    beats "unsure, not looked at". Its evidence comes along renamed E<n> -> R<n>, marked filled_by."""
    ev_dir = store.run_dir / case_id / "evidence"
    evidence = [json.loads(p.read_text()) for p in ev_dir.glob("head_qa.E*.json")] if ev_dir.exists() else []
    verdicts = store.load(case_id, "verdicts.head_qa.json") or []
    rules = {v["watch_key"]: v for v in store.load(case_id, "verdicts.fixed.json") or []}
    rules_ev = {e["evidence_id"]: e for e in (json.loads(p.read_text()) for p in ev_dir.glob("fixed.E*.json"))} if ev_dir.exists() else {}
    rename = lambda x: "R" + x[1:] if isinstance(x, str) and x in rules_ev else x
    out, taken = [], set()
    for v in verdicts:
        r = rules.get(v["watch_key"])
        if v["verdict"] == "unsure" and not v.get("evidence_ids") and r and r.get("evidence_ids"):
            out.append({**r, "watch_id": v["watch_id"], "evidence_ids": [rename(i) for i in r["evidence_ids"]],
                        "filled_by": "rules", "head_qa_said": v.get("sentence", "")})
            taken.update(r["evidence_ids"])
        else:
            out.append(v)
    have = set()
    for eid in taken:  # with the records each one replaces, so a second-opinion chain stays whole
        while eid in rules_ev and eid not in have:
            have.add(eid)
            e = rules_ev[eid]
            evidence.append({k: rename(val) if k in ("evidence_id", "replaced_by", "replaces") else val
                             for k, val in e.items()} | {"filled_by": "rules"})
            eid = e.get("replaces")
    return out, sorted(evidence, key=lambda e: (e["evidence_id"][0], int(e["evidence_id"][1:])))


def severity_both(store: CaseStore, case_id: str) -> dict:
    """C9: the Rule Keeper on both verdict sets (the fixed set is written by C7)."""
    core = load_core(store, case_id)
    case = core["case"]
    out = {"fixed": len(store.load(case_id, "flags.fixed.json", []) or [])}
    if store.load(case_id, "verdicts.head_qa.json") is not None:
        st = store.load(case_id, "head_qa_state.json")
        watch = [WatchItem.from_dict(w) for w in st["watch"]]
        v, evidence = head_qa_record(store, case_id)
        flags = rule_keeper(v, watch, evidence, core["target"], core["look"], case.get("trigger", ""),
                            previous_sheet(case, core["sheets"]), path="head_qa", links=core["cands"].get("links"))
        flags = with_look_flags(flags, store.load(case_id, "looks.json"), core["target"], "head_qa",
                                core["cands"].get("links"), core["look"])
        store.save(case_id, "flags.head_qa.json", flags)
        out["head_qa"] = len(flags)
    return out


def write_final_case_file(llm: LLM, store: CaseStore, case_id: str, intermediate_steps: Any = None) -> dict:
    """The readable case file for the chosen set; also keeps the agent's intermediate steps."""
    core = load_core(store, case_id)
    case = core["case"]
    if intermediate_steps is not None:
        store.save(case_id, "head_qa_steps.json", intermediate_steps)
    choice = store.load(case_id, "choice.json") or choose(store, case_id)
    chosen = choice["chosen"]
    st = store.load(case_id, "head_qa_state.json")
    looks = store.load(case_id, "looks.json") or {"checks": [], "totals": {}}
    notes = [f"Decided by: {'the Head QA' if chosen == 'head_qa' else 'the rules'} — {choice['why']}."] + link_notes(core["cands"].get("links", []))
    notes += look_notes(looks["checks"])
    tool_log = None
    if st is not None:
        sess = HeadQASession(llm, store, case_id)
        if chosen == "head_qa" and not st.get("final_counted"):
            sess.count_final_answer()
            sess.st["final_counted"] = True
            sess.save()
        tool_log = sess.tool_log()
        a = sess.st["agent"]
        notes.append(f"Head QA's own model turns [estimated]: {a['turns']} turns, about {a['input_chars'] // CHARS_PER_TOKEN:,} input tokens, ${a['cost_usd']:.4f}.")
        if sess.st["rejections"]:
            notes.append(f"Verdicts sent back by the check: {len(sess.st['rejections'])} time(s): " +
                         " | ".join("; ".join(r["problems"]) for r in sess.st["rejections"]))
    if chosen == "head_qa":
        watch = [WatchItem.from_dict(w) for w in st["watch"]]
        verdicts, evidence = head_qa_record(store, case_id)
        flags = store.load(case_id, "flags.head_qa.json") or []
        totals = {"cost_usd": core["core_totals"]["cost_usd"] + st["inv"]["cost_usd"] + st["agent"]["cost_usd"] + looks["totals"].get("cost_usd", 0),
                  "seconds": core["core_totals"]["seconds"] + st["inv"]["seconds"] + looks["totals"].get("seconds", 0),
                  "calls": st["inv"]["calls"] + len(core["sheets"]) + 1, "cache_hits": st["inv"]["cache_hits"]}
    else:
        watch = [WatchItem.from_dict(w) for w in store.load(case_id, "watch_list.fixed.json", [])]
        ev_dir = store.run_dir / case_id / "evidence"
        evidence = sorted((json.loads(p.read_text()) for p in ev_dir.glob("fixed.E*.json")), key=lambda e: int(e["evidence_id"][1:]))
        verdicts = store.load(case_id, "verdicts.fixed.json") or []
        flags = store.load(case_id, "flags.fixed.json") or []
        t = store.load(case_id, "totals.fixed.json") or {}
        totals = {"cost_usd": core["core_totals"]["cost_usd"] + t.get("fixed", {}).get("cost_usd", 0) + t.get("looks", {}).get("cost_usd", 0),
                  "seconds": core["core_totals"]["seconds"] + t.get("fixed", {}).get("seconds", 0) + t.get("looks", {}).get("seconds", 0),
                  "calls": t.get("fixed", {}).get("calls", 0), "cache_hits": t.get("fixed", {}).get("cache_hits", 0)}
    md = write_case_file(case, watch, evidence, verdicts, flags, "the Head QA" if chosen == "head_qa" else "rules (fixed path)",
                         totals, tool_log=tool_log, notes=notes)
    store.save(case_id, "case_file.md", md)
    real = [f for f in flags if f["status"] == "flag"]
    status = {"case_id": case_id, "status": "done", "chosen": chosen, "flags": len(real),
              "unsure": len([f for f in flags if f["status"] == "unsure"]), "cost_usd": round(totals["cost_usd"], 5), "seconds": round(totals["seconds"], 1)}
    store.save(case_id, "status.json", status)
    return status


def mark_couldnt_check(store: CaseStore, case_id: str, why: str) -> dict:
    out = {"case_id": case_id, "status": "couldnt_check", "why": why}
    store.save(case_id, "status.json", out)
    store.save(case_id, "case_file.md", f"# Case {case_id}\n\n**Couldn't check.** {why}\n\nA person must look at this photo. "
                                        "It never counts as a pass.\n")
    return out


def finish_fallback(llm: LLM, store: CaseStore, case_id: str, why: str = "", ts: TestSet | None = None) -> dict:
    """The child workflow failed or timed out. Finish the case with the fixed path, starting
    the case itself if the Head QA never did, or mark it "couldn't check" if a standard
    step fails."""
    if llm.budget.spent() >= llm.budget.limit:
        out = {"case_id": case_id, "status": "not_run", "why": "money stop"}
        store.save(case_id, "status.json", out)
        return out
    try:
        ensure_core(llm, store, case_id, ts)
    except CouldntCheck as e:
        return mark_couldnt_check(store, case_id, f"A standard step failed ({e}; {why or 'the workflow failed'}).")
    except BudgetStop:
        out = {"case_id": case_id, "status": "not_run", "why": "money stop"}
        store.save(case_id, "status.json", out)
        return out
    st = store.load(case_id, "head_qa_state.json")
    if st is None and why:
        store.save(case_id, "fallback_why.json", {"why": why})
    if st is not None and st["status"] == "open":
        st["status"] = "head_qa_failed"
        st["fail_reason"] = why or "the child workflow failed or timed out"
        store.save(case_id, "head_qa_state.json", st)
    try:
        if store.load(case_id, "verdicts.fixed.json") is None:
            investigate_fixed_case(llm, store, case_id, ts)
        choose(store, case_id)
        severity_both(store, case_id)
        return write_final_case_file(llm, store, case_id)
    except BudgetStop:
        out = {"case_id": case_id, "status": "not_run", "why": "money stop"}
        store.save(case_id, "status.json", out)
        return out
