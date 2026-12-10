"""The Fixed-path Investigator: the Head QA's job, done by fixed rules.

It is the baseline the Head QA is compared with, and the fallback when the Head QA fails. Same Question
Builder, same evidence table, same answer cache as the Head QA.

Rules:
- Watch list: the version 1 candidates (extra and missing), plus focus items from code
  only: sheet differences for "photo moved", "photo reused" and "recipe changed"
  triggers, and edit-note words that match an ingredient name exactly.
- Region: an extra candidate's own box. A focus item: the item the link table ties to it,
  else the largest blind-look item of its visual family; if none, or that zoom gives "no
  conclusion", a hunt. A missing candidate: the item the link table paired it with ("could be"), else a hunt.
- Second opinion: on every "unsure, waiting" zoom and every main ingredient not found.
- The third zoom trigger (a must-see detail answered "can't tell") is out of
  version 1 for both paths: only extra and missing raise flags.
"""

from __future__ import annotations

from pathlib import Path

from .core import word_lists
from .investigate import Investigation
from .questions import (
    WatchItem, add_focus, box_area, focus_from_diff, focus_from_edit_note_exact, sheet_diff, verdict_from_evidence,
)

DIFF_TRIGGERS = ("photo_moved_country", "photo_reused", "recipe_changed")


def fixed_focus(watch: list[WatchItem], target_sheet: dict, other_sheets: dict[str, dict], trigger: str, edit_note: str | None) -> list[dict]:
    """Add the fixed path's focus items. Returns a log of what was added or merged."""
    log = []
    if trigger in DIFF_TRIGGERS:
        for name, other in other_sheets.items():
            for iid in focus_from_diff(sheet_diff(target_sheet, other)):
                r = add_focus(watch, target_sheet, iid, "sheet_diff", f"'visible' differs between the target sheet and {name}")
                log.append({"ingredient_id": iid, "origin": "sheet_diff", **r})
    for iid in focus_from_edit_note_exact(edit_note):
        r = add_focus(watch, target_sheet, iid, "edit_note", f"the edit note names it exactly ({edit_note})")
        log.append({"ingredient_id": iid, "origin": "edit_note", **r})
    return log


def _focus_region(inv: Investigation, w: WatchItem) -> str | None:
    """The photo item that could be the target: one the link table ties to it (or to a food that
    looks the same), else the largest item of the target's visual family."""
    wl = word_lists()
    t = w.target
    tied = {l["item_n"] for l in inv.ctx.cands.get("links", []) if l["item_n"] is not None and l["ingredient_id"]
            and wl.same_look(l["ingredient_id"], t) and l["status"] in ("linked", "needs_closeup", "needs_person")}
    items = inv.ctx.look.get("items", [])
    fits = [i for i in items if i["item_n"] in tied] or [i for i in items if i.get("family") == wl.class_of(t)]
    if not fits:
        return None
    best = max(fits, key=lambda i: (box_area(i["box"]), -i["item_n"]))
    return f"item:{best['item_n']}"


def investigate_item(inv: Investigation, w: WatchItem) -> list[str]:
    """Run the rules for one watched item. Returns the evidence IDs made."""
    made = []

    def do(rec):
        if "evidence_id" in rec:
            made.append(rec["evidence_id"])
        return rec

    if w.kind == "extra":
        rec = do(inv.zoom_check(w, f"item:{w.item_n}"))
        if rec.get("result") == "unsure_waiting":
            do(inv.second_opinion(w, rec["evidence_id"]))
        return made

    if w.kind in ("focus", "missing"):
        # a focus item: the item that could be it; a missing food: the item the link table paired it with
        region = _focus_region(inv, w) if w.kind == "focus" else (f"item:{w.region_item}" if w.region_item else None)
        if region:
            rec = do(inv.zoom_check(w, region))
            if rec.get("result") == "unsure_waiting":
                rec = do(inv.second_opinion(w, rec["evidence_id"]))
            # a missing food's close-up only looks at the item it was paired with; "unsure" there
            # can't settle whether the food is elsewhere on the plate, so the plate search still runs
            settled = rec.get("result") not in ("no_conclusion", "unsure") if w.kind == "missing" else rec.get("result") != "no_conclusion"
            if settled:
                return made
    # missing candidate, or a focus item with no region or no conclusion: hunt
    rec = do(inv.hunt(w))
    if rec.get("reading") == "not_found" and w.main:
        do(inv.second_opinion(w, rec["evidence_id"]))
    return made


def investigate_fixed(inv: Investigation, watch: list[WatchItem]) -> list[dict]:
    """Investigate every watched item by rules, then derive each verdict from the evidence."""
    for w in watch:
        investigate_item(inv, w)
    verdicts = []
    for w in watch:
        v, ids = verdict_from_evidence(w, inv.evidence)
        verdicts.append({"watch_id": w.watch_id, "watch_key": w.key, "verdict": v, "evidence_ids": ids,
                         "sentence": _sentence(w, v, inv.evidence, ids)})
    return verdicts


def _sentence(w: WatchItem, verdict: str, evidence: list[dict], ids: list[str]) -> str:
    wl = word_lists()
    recs = [e for e in evidence if e["evidence_id"] in ids]
    what = (f"item {w.item_n} ({w.name})" if w.kind == "extra" else wl.name(w.target))
    if verdict == "couldnt_check":
        return f"A tool failed while checking {what}; a person must look."
    if verdict == "unsure":
        reasons = sorted({e.get("reading", "?") for e in recs}) or ["no usable evidence"]
        return f"The evidence on {what} doesn't settle it ({', '.join(reasons)}); a person decides."
    if w.kind == "extra":
        food = next((e.get("food") for e in recs if e.get("food")), None)
        name = wl.name(food) if food else "an unlisted food"
        return (f"Zoomed on {what}: it is {name}, which the recipe doesn't allow." if verdict == "confirmed"
                else f"Zoomed on {what}: it is {name}, which the recipe allows.")
    found = any(e.get("reading") == "is_there" for e in recs)
    if found:
        return f"{wl.name(w.target).capitalize()} is on the plate" + (" but the recipe doesn't have it." if verdict == "confirmed" else ", as the recipe expects.")
    return f"A tile-by-tile hunt didn't find {wl.name(w.target)}" + (", which the recipe expects." if verdict == "confirmed" else ", which is right for this recipe.")


# ---------------------------------------------------------------- running cases (command line first)

import copy  # noqa: E402
import json  # noqa: E402
import time  # noqa: E402
from datetime import datetime, timezone  # noqa: E402

from .core import CaseStore, TestSet, blind_look, candidates_from_links, link_items, recipe_request, sheet_from_result  # noqa: E402
from .investigate import CaseContext  # noqa: E402
from .llm import LLM, BudgetStop, CouldntCheck  # noqa: E402
from .questions import WatchItem as _W, add_special_checks, watch_list_from_candidates  # noqa: E402
from .looks import add_recipe_facts, look_flags, look_notes, run_look_check  # noqa: E402
from .rules import link_notes, lookalike_notes, rule_keeper, write_case_file  # noqa: E402


def step_prepare(ts: TestSet, case: dict, store: CaseStore) -> dict:
    """Step 2 (C1). The photo was made neutral when the test set was built; here the case
    folder gets its paperwork, the photo's location and the recipe's country."""
    cid = case["case_id"]
    paperwork = ts.paperwork(case["photo"])
    if not ts.photo_path(case["photo"]).exists():
        raise CouldntCheck(f"photo {case['photo']} is missing")
    target_recipe = ts.recipe(case["target_version"])
    data = {**case, "paperwork": paperwork, "photo_path": str(ts.photo_path(case["photo"])),
            "recipe_country": target_recipe.get("country", "")}
    store.save(cid, "case.json", data)
    return data


def step_sheets(llm: LLM, ts: TestSet, case: dict, store: CaseStore) -> dict:
    """Step 1 (C2): a journey sheet for the target version and every comparison version.

    Recipes are read ahead of time (`python -m engine read-recipes`), so these are normally
    answer-cache hits. A version that wasn't read yet is read here, all of them at the same
    time; one that fails makes the case "couldn't check", never a pass."""
    cid = case["case_id"]
    raw = store.case_dir(cid) / "llm_raw"
    versions = [case["target_version"]] + list(case.get("compare_versions", []))
    recipes = {v: ts.recipe(v) for v in versions}
    results = llm.generate_many([recipe_request(llm, recipes[v], raw_dir=raw) for v in versions])
    failed = [f"{v}: {r}" for v, r in zip(versions, results) if isinstance(r, Exception)]
    if failed:
        raise CouldntCheck("journey sheet failed: " + "; ".join(failed))
    sheets = {}
    for v, res in zip(versions, results):
        sh = add_recipe_facts(sheet_from_result(res, recipes[v]), recipes[v])  # grams per plate, skin side
        sh["country"] = recipes[v].get("country", "")
        store.save(cid, f"sheet.{v}.json", sh)
        sheets[v] = sh
    return sheets


def step_look(llm: LLM, ts: TestSet, case: dict, store: CaseStore) -> dict:
    """Step 3 (C3): the blind look, photo only."""
    cid = case["case_id"]
    look = blind_look(llm, ts.photo_path(case["photo"]), raw_dir=store.case_dir(cid) / "llm_raw")
    store.save(cid, "blind_look.json", look)
    return look


def step_link(llm: LLM, case: dict, store: CaseStore) -> dict:
    """Step 4 (C4): the link table, the candidates and the pre-loaded watch list."""
    cid = case["case_id"]
    target = store.load(cid, f"sheet.{case['target_version']}.json")
    look = store.load(cid, "blind_look.json")
    if target is None or look is None:
        raise CouldntCheck("linking needs the journey sheet and the blind look first")
    links, meta = link_items(llm, target, look, raw_dir=store.case_dir(cid) / "llm_raw")
    cands = {**candidates_from_links(target, look, links), "meta": meta}
    watch = watch_list_from_candidates(cands)
    # special checks become focus items here, so both paths start from the same watch list
    cands["special_unmapped"] = add_special_checks(watch, target, case.get("special_checks"))
    store.save(cid, "candidates.json", cands)
    store.save(cid, "watch_list.json", [w.to_dict() for w in watch])
    return {"candidates": cands, "watch": watch}


def load_core(store: CaseStore, case_id: str) -> dict:
    """The core results, read back from the case folder (for the endpoints and the fallback)."""
    case = store.load(case_id, "case.json")
    if case is None:
        raise CouldntCheck("the core steps haven't run")
    versions = [case["target_version"]] + list(case.get("compare_versions", []))
    sheets = {v: store.load(case_id, f"sheet.{v}.json") for v in versions}
    look = store.load(case_id, "blind_look.json")
    cands = store.load(case_id, "candidates.json")
    if any(sh is None for sh in sheets.values()) or look is None or cands is None:
        raise CouldntCheck("the core steps didn't finish")
    watch = [_W.from_dict(w) for w in store.load(case_id, "watch_list.json", [])]
    link = cands.get("meta", {})  # the Matcher's call (none when it failed and everything is checked)
    cost = sum(sh["meta"]["cost_usd"] for sh in sheets.values()) + look["meta"]["cost_usd"] + link.get("cost_usd", 0.0)
    secs = sum(sh["meta"]["seconds"] for sh in sheets.values()) + look["meta"]["seconds"] + link.get("seconds", 0.0)
    return {"case": case, "sheets": sheets, "target": sheets[case["target_version"]], "look": look, "cands": cands,
            "watch": watch, "paperwork": case.get("paperwork", {}), "photo_path": case.get("photo_path"),
            "core_totals": {"cost_usd": cost, "seconds": secs}}


def core_steps(llm: LLM, ts: TestSet, case: dict, store: CaseStore) -> dict:
    """Steps 2, 1, 3, 4 in a fixed order. Raises CouldntCheck or BudgetStop."""
    step_prepare(ts, case, store)
    step_sheets(llm, ts, case, store)
    step_look(llm, ts, case, store)
    step_link(llm, case, store)
    return load_core(store, case["case_id"])


def previous_sheet(case: dict, sheets: dict) -> dict | None:
    if case.get("trigger") == "recipe_changed" and case.get("compare_versions"):
        return sheets.get(case["compare_versions"][0])
    return None


def look_step(llm: LLM, ctx: CaseContext, core: dict, store: CaseStore) -> dict:
    """The look check, once per case: both paths' flags take its result. Saved as looks.json, and each
    question as evidence/looks.L<n>.json for the review page."""
    inv = Investigation(llm, ctx, "looks")
    checks = run_look_check(inv, core["target"], core["look"], core["cands"].get("links", []))
    for c in checks:
        store.save(ctx.case_id, f"evidence/looks.{c['check_id']}.json", c)
    out = {"checks": checks, "totals": inv.totals()}
    store.save(ctx.case_id, "looks.json", out)
    return out


def with_look_flags(flags: list[dict], looks: dict | None, target: dict, path: str, links: list[dict] | None = None,
                    look: dict | None = None) -> list[dict]:
    """A path's flags with the look check's added, numbered again, then the grey look-alike notes."""
    out = flags + look_flags((looks or {}).get("checks", []), target, path)
    for i, f in enumerate(out, 1):
        f["flag_id"] = f"F{i}"
    notes = lookalike_notes(links or [], look or {}, target, path)
    for i, f in enumerate(notes, 1):
        f["flag_id"] = f"N{i}"
    return out + notes


def finish_fixed(llm: LLM, case: dict, core: dict, store: CaseStore, decided_by: str = "rules (fixed path)",
                 extra_notes: list[str] | None = None) -> dict:
    """Also used as C7 (POST /investigate_fixed) after the Head QA, sharing its answer cache."""
    """The fixed path after the core: focus items, investigation, verdicts, flags, case file."""
    cid = case["case_id"]
    watch = [_W.from_dict(w.to_dict()) for w in core["watch"]]
    others = {v: s for v, s in core["sheets"].items() if v != case["target_version"]}
    focus_log = fixed_focus(watch, core["target"], others, case.get("trigger", ""), core["paperwork"].get("edit_note"))
    ctx = CaseContext(cid, Path(core["photo_path"]), core["target"], core["look"], core["cands"], store.case_dir(cid))
    inv = Investigation(llm, ctx, "fixed")
    verdicts = investigate_fixed(inv, watch)
    store.save(cid, "watch_list.fixed.json", [w.to_dict() for w in watch])
    store.save(cid, "focus_log.fixed.json", focus_log)
    store.save(cid, "verdicts.fixed.json", verdicts)
    looks = look_step(llm, ctx, core, store)
    flags = with_look_flags(rule_keeper(verdicts, watch, inv.evidence, core["target"], core["look"], case.get("trigger", ""),
                                        previous_sheet(case, core["sheets"]), path="fixed", links=core["cands"].get("links")),
                            looks, core["target"], "fixed", core["cands"].get("links"), core["look"])
    store.save(cid, "flags.fixed.json", flags)
    totals = {"core": core["core_totals"], "fixed": inv.totals(), "looks": looks["totals"]}
    hunts = [e for e in inv.evidence if e["type"] == "hunt"]
    store.save(cid, "totals.fixed.json", {**totals, "hunts": len(hunts),
                                          "hunts_pass2_changed": sum(1 for h in hunts if h.get("pass2_changed"))})
    path_totals = {"cost_usd": core["core_totals"]["cost_usd"] + inv.cost_usd + looks["totals"]["cost_usd"],
                   "seconds": core["core_totals"]["seconds"] + inv.seconds + looks["totals"]["seconds"],
                   "calls": inv.calls + len(core["sheets"]) + 2 + looks["totals"]["calls"],
                   "cache_hits": inv.cache_hits + looks["totals"]["cache_hits"]}
    notes = list(extra_notes or [])
    sheet_notes = core["target"].get("check_notes", [])
    if sheet_notes:
        notes.append("Code checks on the journey sheet: " + "; ".join(sheet_notes))
    notes += link_notes(core["cands"].get("links", [])) + ([core["cands"]["meta"]["fallback"]] if core["cands"].get("meta", {}).get("fallback") else [])
    notes += look_notes(looks["checks"])
    notes += [f"Special check not understood, for a person: {c.get('food')} ({c['why']})." for c in core["cands"].get("special_unmapped", [])]
    md = write_case_file({**case}, watch, inv.evidence, verdicts, flags, decided_by, path_totals, notes=notes)
    return {"watch": watch, "evidence": inv.evidence, "verdicts": verdicts, "flags": flags, "totals": path_totals, "case_file": md}


def run_fixed_case(llm: LLM, ts: TestSet, case: dict, store: CaseStore) -> dict:
    cid = case["case_id"]
    t0 = time.monotonic()
    try:
        core = core_steps(llm, ts, case, store)
        res = finish_fixed(llm, case, core, store)
    except BudgetStop:
        store.save(cid, "status.json", {"status": "not_run", "why": "money stop"})
        raise
    except CouldntCheck as e:
        store.save(cid, "status.json", {"status": "couldnt_check", "why": str(e)})
        store.save(cid, "case_file.md", f"# Case {cid}\n\n**Couldn't check.** A core step failed twice: {e}\n\nA person must look at this photo. It never counts as a pass.\n")
        return {"case_id": cid, "status": "couldnt_check", "why": str(e)}
    store.save(cid, "choice.json", {"chosen": "fixed", "why": "this run uses the fixed path alone"})
    store.save(cid, "case_file.md", res["case_file"])
    out = {"case_id": cid, "status": "done", "flags": len([f for f in res["flags"] if f["status"] == "flag"]),
           "unsure": len([f for f in res["flags"] if f["status"] == "unsure"]), "watched": len(res["watch"]),
           "cost_usd": round(res["totals"]["cost_usd"], 5), "seconds": round(res["totals"]["seconds"], 1),
           "wall_seconds": round(time.monotonic() - t0, 1)}
    store.save(cid, "status.json", out)
    return out


def run_fixed(llm: LLM, ts: TestSet, run_id: str, case_ids: list[str] | None = None, echo=print) -> dict:
    store = CaseStore(llm.settings.runs_dir, run_id)
    cases = [c for c in ts.cases() if not case_ids or c["case_id"] in case_ids]
    results, stopped = [], None
    for i, case in enumerate(cases):
        try:
            r = run_fixed_case(llm, ts, case, store)
        except BudgetStop as e:
            stopped = str(e)
            for c in cases[i:]:
                results.append({"case_id": c["case_id"], "status": "not_run", "why": "money stop"})
                store.save(c["case_id"], "status.json", {"status": "not_run", "why": "money stop"})
            echo(f"MONEY STOP: {e}. Remaining cases are 'not run'. Ask before going on.")
            break
        results.append(r)
        echo(f"{r['case_id']}: {r['status']}" + (f", {r.get('flags')} flags, {r.get('unsure')} unsure, ${r.get('cost_usd')}, {r.get('seconds')} s" if r["status"] == "done" else f" ({r.get('why', '')[:120]})"))
    summary = {"run_id": run_id, "path": "fixed", "at": datetime.now(timezone.utc).isoformat(),
               "spent_total_usd": round(llm.budget.spent(), 4), "money_stop": stopped, "cases": results}
    store.run_dir.mkdir(parents=True, exist_ok=True)
    (store.run_dir / "summary.fixed.json").write_text(json.dumps(summary, indent=1))
    return summary
