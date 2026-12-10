"""The Rule Keeper (Step 7) and the Case File Writer. Plain code, no AI (the rules wall).

Severity follows Step 7. Where Step 7 leaves a gap, the reading below is a judgement call:
- extra food:  high if it sits in a side bowl, carries an allergen, or is a protein or
  starch (a different main food); medium if the latest recipe change removed that very
  item, or it's another non-garnish food (vegetable, sauce, dairy, fruit); low for any
  other garnish or seasoning.
- missing food: low for a drink's garnish (the sheet puts it in a glass); high for a main
  ingredient; low for a food seen inside another part of the dish (sesame seeds in a dip);
  high for a dip or side served in its own bowl; low if the row was only inferred;
  medium otherwise, a garnish included.
- unsure and couldn't-check verdicts go to a person as "unsure", with no severity.
- a photo item that looks the same as a recipe food but differs in an allergen goes to a
  person as "unsure": a photo can't check it. A look-alike with the same allergens
  passes, and the case file says so.
The edit note is filled from the journey sheet and the verdict only, so it can't make
things up. At most one flag per ingredient per case; an unidentified extra gets one flag
per blind-look item.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .core import _norm, seen_inside, sheet_row, word_lists
from .questions import WatchItem, sheet_diff

WHERE = {"on_top": "the top of the dish", "mixed_in": "the dish", "underneath": "under the food",
         "beside": "beside the food", "in_side_bowl": "the side bowl", "in_glass": "the glass"}
SEV_ORDER = {"high": 3, "medium": 2, "low": 1, None: 0}


def _removed_by_latest_change(iid: str, trigger: str, target: dict, previous: dict | None) -> bool:
    if trigger != "recipe_changed" or previous is None:
        return False
    for d in sheet_diff(previous, target):
        if d["ingredient_id"] == iid and d["a"].get("visible") in ("must_see", "may_see") and d["b"].get("visible") in ("absent", "must_not_see"):
            return True
    return False


def extra_severity(iid: str | None, side_bowl: bool, trigger: str, target: dict, previous: dict | None) -> tuple[str, str]:
    wl = word_lists()
    if side_bowl:  # from the photo step's vessel list
        return "high", "extra food in a side bowl that isn't in the box"
    if iid is None:
        return "medium", "food the recipe doesn't have, not identified"
    if wl.allergen(iid):
        return "high", f"extra food with an allergen ({wl.allergen(iid)})"
    role = wl.role(iid)
    if role in ("protein", "starch"):
        return "high", f"a different main food ({role})"
    if _removed_by_latest_change(iid, trigger, target, previous):
        return "medium", "the latest recipe change removed this very item (stale photo)"
    if role in ("vegetable", "sauce", "dairy", "fruit"):
        return "medium", f"extra {role} the recipe doesn't have"
    return "low", "extra garnish or seasoning"


def missing_severity(row: dict | None, iid: str) -> tuple[str, str]:
    """A food the steps put on the plate matters even when it's small. A garnish in a
    glass belongs to a drink, not the dish: never "a dip is missing"."""
    if row and row.get("where") == "in_glass":
        return "low", "a drink's garnish is missing"
    if row and row.get("main"):
        return "high", "a main ingredient is missing"
    if seen_inside(row):  # seeds in a dip: the dip has its own row and flag
        return "low", "a food seen inside another part of the dish is missing"
    if row and row.get("source") == "inferred":
        return "low", "based only on an inferred detail"
    if row and row.get("where") == "in_side_bowl":
        return "high", "a dip or side served in its own bowl is missing"
    if word_lists().role(iid) == "garnish":
        return "medium", "a garnish the steps name is missing"
    return "medium", "an expected food is missing"


def flag_name(iid: str, row: dict | None) -> str:
    """The food-list name, then the recipe's own words when they differ ("teriyaki sauce (honey soy glaze)"), so a
    flag never seems to invent a food the box holds under another name. The row's kind holds
    the recipe's name for what is on the plate: the component's name, or the ingredient line's."""
    name = word_lists().name(iid)
    own = (row or {}).get("kind") or ""
    return f"{name} ({own})" if own and _norm(own) != _norm(name) else name


def _food_from_evidence(evidence: list[dict], ids: list[str]) -> str | None:
    for e in evidence:
        if e["evidence_id"] in ids and e.get("food"):
            return e["food"]
    return None


def _place(item: dict | None) -> str:
    return "the side bowl" if (item or {}).get("side_bowl") else WHERE.get((item or {}).get("where", ""), "the dish")


def edit_note(kind: str, iid: str | None, item: dict | None, row: dict | None, more: tuple = ()) -> str:
    """A plain note for a retoucher, from the sheet and the verdict only (Step 7). An extra food seen in
    several spots names every place, so none is left in the photo."""
    wl = word_lists()
    name = wl.name(iid) if iid else (item.get("name") if item else "unlisted food")
    if kind == "extra":
        places = " and from ".join(dict.fromkeys(_place(i) for i in (item, *more)))
        return f"Remove the {name} from {places}. The recipe doesn't have it."
    bits = []
    if row:
        for k in ("form", "cooked"):
            v = row.get(k)
            if v and v not in ("not_stated", "cant_tell"):
                bits.append(v.replace("_", " "))
        place = WHERE.get(row.get("where", ""), None)
    else:
        place = None
    desc = f" ({', '.join(bits)})" if bits else ""
    where = f", {place}" if place else ""
    return f"Add the {name}{desc}{where}: the recipe has it."


def _tally(rec: dict) -> str:
    return ", ".join(f"{k}: {n}" for k, n in rec["settled"]["tally"].items())


def rule_keeper(verdicts: list[dict], watch: list[WatchItem], evidence: list[dict], target: dict, look: dict,
                trigger: str, previous: dict | None = None, path: str = "", links: list[dict] | None = None) -> list[dict]:
    """Turn verdicts into flags. Runs on both verdict sets. The link table adds the look-alikes
    a photo can't check, the same on both paths."""
    by_id = {w.watch_id: w for w in watch}
    items = {i["item_n"]: i for i in look.get("items", [])}
    flags: dict[str, dict] = {}
    seen: dict[str, list] = {}  # the watched items behind each flag, for its spots and its note
    for v in verdicts:
        w = by_id[v["watch_id"]]
        verdict = v["verdict"]
        item = items.get(w.item_n) if w.item_n else None
        # a verdict the Head QA settled by one more look stays in front of a person, marked
        settled = next((e for e in evidence if e["evidence_id"] in v.get("evidence_ids", []) and (e.get("settled") or {}).get("decided")), None)
        if verdict == "dropped":
            if settled:
                name = w.name or (word_lists().name(w.target) if w.target else "this item")
                flags[f"cleared:{w.key}"] = {
                    "flag_key": f"cleared:{w.key}", "status": "note", "kind": "settled_no_problem", "ingredient_id": w.target,
                    "ingredient": name, "severity": None, "settled": settled["settled"],
                    "severity_reason": f"the checks disagreed; after one more look, the majority said no problem ({_tally(settled)})",
                    "edit_note": "", "watch_ids": [w.watch_id], "item_n": w.item_n, "box": (item or {}).get("box"),
                    "evidence_ids": v.get("evidence_ids", []),
                    "sentence": f"Cleared by the AI manager: {v.get('sentence', '')}", "recipe_line": "", "path": path}
            continue
        if w.kind == "extra":
            iid = _food_from_evidence(evidence, v.get("evidence_ids", [])) if verdict == "confirmed" else None
            kind = "extra"
        elif w.side == "must_see":
            iid, kind = w.target, "missing"
        else:
            iid, kind = w.target, "extra"
        row = sheet_row(target, iid) if iid else None
        if verdict in ("unsure", "couldnt_check"):
            sev, why = None, ("a tool failed; a person must look" if verdict == "couldnt_check" else "the evidence doesn't settle it")
            status = "unsure"
            note = ""
        else:
            status = "flag"
            if kind == "extra":
                sev, why = extra_severity(iid, bool((item or {}).get("side_bowl")), trigger, target, previous)
            else:
                sev, why = missing_severity(row, iid)
            # the mirror rule names the food by the most common answer and says so
            uncertain = [e["note"] for e in evidence if e["evidence_id"] in v.get("evidence_ids", []) and e.get("note")]
            if uncertain:
                why = f"{why}; {uncertain[0]}"
            if settled:
                why = f"{why}; the checks disagreed, so the AI manager took one more look and the majority decided ({_tally(settled)})"
            note = edit_note(kind, iid, item, row)
        key = (f"{kind}:{iid}" if (iid and status == "flag") else f"{kind}:{w.key}")
        flag = {"flag_key": key, "status": status, "kind": kind, "ingredient_id": iid,
                **({"settled": settled["settled"]} if settled and status == "flag" else {}),
                "ingredient": flag_name(iid, row) if iid else (w.name or "unidentified food"),
                "severity": sev, "severity_reason": why, "edit_note": note, "watch_ids": [w.watch_id],
                "item_n": w.item_n, "box": (item or {}).get("box"), "evidence_ids": v.get("evidence_ids", []),
                "spots": [{"item_n": w.item_n, "box": item["box"]}] if (item or {}).get("box") else [],
                "sentence": v.get("sentence", ""), "recipe_line": (row or {}).get("name_in_recipe", ""),
                "path": path}
        old = flags.get(key)
        seen.setdefault(key, []).append(item)
        if old is None:
            flags[key] = flag
        else:  # one flag per ingredient: keep the higher severity, list every watched item and every spot
            old["watch_ids"] += flag["watch_ids"]
            old["evidence_ids"] += flag["evidence_ids"]
            old["spots"] += flag["spots"]
            if old["kind"] == "extra" and old["edit_note"]:
                first, *more = seen[key]
                old["edit_note"] = edit_note("extra", old["ingredient_id"], first, None, tuple(more))
            if SEV_ORDER[flag["severity"]] > SEV_ORDER[old["severity"]]:
                old.update(severity=flag["severity"], severity_reason=flag["severity_reason"])
    for l in links or []:
        if l["status"] != "needs_person":
            continue
        item = items.get(l["item_n"], {})
        key = f"cant_check_photo:item{l['item_n']}"
        flags[key] = {"flag_key": key, "status": "unsure", "kind": "cant_check_photo", "ingredient_id": l["ingredient_id"],
                      "ingredient": flag_name(l["ingredient_id"], sheet_row(target, l["ingredient_id"])), "severity": None,
                      "severity_reason": "a look-alike with a different allergen; a photo can't check it",
                      "edit_note": "", "watch_ids": [], "item_n": l["item_n"], "box": item.get("box"), "evidence_ids": [],
                      "sentence": f"Photo item {l['item_n']} ({item.get('description') or item.get('name', '')}) {l['note']}. A person decides.",
                      "recipe_line": (sheet_row(target, l["ingredient_id"]) or {}).get("name_in_recipe", ""), "path": path}
    out = list(flags.values())
    for i, f in enumerate(out, 1):
        f["flag_id"] = f"F{i}"
    return out


def link_notes(links: list[dict]) -> list[str]:
    """The case file's notes from the link table: look-alikes that passed, and look-alikes cut small that count
    as the recipe's food, so a person reading the case can still see a possible swap."""
    out = []
    for l in links:
        if l["status"] != "linked" or not l.get("note"):
            continue
        if l["how"] == "looks_same":
            out.append(f"Photo item {l['item_n']} {l['note']}; it counts as the recipe's food.")
        elif l["how"] == "cut_small":
            out.append(f"Photo item {l['item_n']} {l['note']} (the rule for look-alikes cut small).")
    return out


def lookalike_notes(links: list[dict], look: dict, target: dict, path: str) -> list[dict]:
    """When the rule for look-alikes cut small lets a photo item count as the recipe's food under
    another name (chopped coriander for the recipe's parsley), the review page shows a grey line: not a flag, not
    "please check", but a person sees the possible swap in a second. Status "note": every count of flags
    and "please check" items leaves it out."""
    wl = word_lists()
    items = {it["item_n"]: it for it in look.get("items", [])}
    out = []
    for l in links:
        if l.get("how") != "cut_small" or not l.get("seen_as"):
            continue
        rid, said, row = l["ingredient_id"], l["seen_as"], sheet_row(target, l["ingredient_id"])
        out.append({"flag_key": f"lookalike:{rid}:{said}", "status": "note", "kind": "lookalike_not_checked",
                    "ingredient_id": rid, "ingredient": flag_name(rid, row), "severity": None,
                    "severity_reason": f"look-alike, not checked: the photo step named it {wl.name(said)}",
                    "edit_note": "", "watch_ids": [], "item_n": l.get("item_n"),
                    "box": (items.get(l.get("item_n")) or {}).get("box"), "evidence_ids": [],
                    "sentence": f"Photo item {l.get('item_n')} looks like {wl.name(said)}. The recipe's {wl.name(rid)} is cut small, "
                                f"and the two can't be told apart cut small, so it counts as the {wl.name(rid)}. Not checked.",
                    "recipe_line": (row or {}).get("name_in_recipe", ""), "path": path})
    return out


# ---------------------------------------------------------------- the case file


def _ask_line(ask: dict, answer: str | None) -> str:
    wl = word_lists()
    opts = ", ".join(f"({k}) {('none of these' if v == 'none_of_these' else 'can\'t tell' if v == 'cant_tell' else wl.name(v))}" for k, v in ask["options"].items())
    ans = answer if answer in (None, "none_of_these", "cant_tell") else wl.name(answer)
    return f"{opts} → **{ans}**"


def write_case_file(case: dict, watch: list[WatchItem], evidence: list[dict], verdicts: list[dict], flags: list[dict],
                    decided_by: str, totals: dict, tool_log: list[dict] | None = None, notes: list[str] | None = None) -> str:
    """The readable investigation for one case."""
    wl = word_lists()
    lines = [f"# Case {case['case_id']}", "",
             f"- **Trigger:** {case.get('trigger', '?')}",
             f"- **Checked against:** {case.get('target_version', '?')}" + (f" (compared with {', '.join(case.get('compare_versions', []))})" if case.get("compare_versions") else ""),
             f"- **Decided by:** {decided_by}",
             f"- **Cost and time:** ${totals.get('cost_usd', 0):.4f}, {totals.get('seconds', 0):.1f} s, {totals.get('calls', 0)} AI calls ({totals.get('cache_hits', 0)} from the cache, charged at full cost)",
             ""]
    for n in notes or []:
        lines.append(f"> {n}")
    if notes:
        lines.append("")
    vmap = {v["watch_id"]: v for v in verdicts}
    for w in watch:
        v = vmap.get(w.watch_id, {})
        what = f"item {w.item_n}, \"{w.name}\"" if w.kind == "extra" else wl.name(w.target)
        lines += [f"## {w.watch_id}: {w.kind} — {what}", ""]
        for r in w.reasons:
            lines.append(f"- Watched because: {r}")
        lines.append(f"- Proof needed: confirmed = {w.needs['confirmed']}; dropped = {w.needs['dropped']}")
        for e in [e for e in evidence if e.get("watch_key") == w.key]:
            tag = " (replaced by a second opinion)" if e.get("replaced_by") else ""
            if e["type"] in ("zoom", "second_opinion_zoom"):
                lines.append(f"- **{e['evidence_id']}** {e['type'].replace('_', ' ')} on {e.get('region')}{' (its own box)' if e.get('own_box') else ''}{tag}")
                for ask, ans in zip(e.get("asks", []), e.get("answers", [])[-len(e.get('asks', [])):] if e.get("asks") else []):
                    lines.append(f"  - {_ask_line(ask, ans)}")
                if e.get("decoys"):
                    lines.append(f"  - Decoys {', '.join(e['decoys'])}: {'clean' if e.get('decoys_clean') else 'a decoy got a yes'}")
            else:
                lines.append(f"- **{e['evidence_id']}** {e['type'].replace('_', ' ')}, 4 tiles{tag}: pass 1 {e.get('pass1')}"
                             + (f", pass 2 {e.get('pass2')}" if e.get("pass2") else "")
                             + (f", follow-up on tile {e.get('followup_tile')}: {e.get('followup')}" if e.get("followup") else "")
                             + (f", pass 3 {e.get('pass3')}" if e.get("pass3") else ""))
            lines.append(f"  - Reading: {e.get('reading')} → {e.get('result')}")
        lines += [f"- **Verdict: {v.get('verdict', '—')}** — {v.get('sentence', '')}", ""]
    if tool_log:
        lines += ["## Head QA tool calls", ""]
        for t in tool_log:
            lines.append(f"- `{t['tool']}` — {t.get('reason', '')} → {t.get('summary', '')}")
        lines.append("")
    lines += ["## Flags", ""]
    if not flags:
        lines.append("No flags: the photo matches the recipe on everything watched.")
    for f in flags:
        if f["status"] == "note":
            lines.append(f"- **{f['flag_id']} look-alike, not checked** ({f['ingredient']}): {f['sentence']}")
        elif f["status"] == "unsure":
            lines.append(f"- **{f['flag_id']} unsure** ({f['kind']}, {f['ingredient']}): {f['severity_reason']}. A person decides.")
        else:
            lines.append(f"- **{f['flag_id']} {f['severity']}** ({f['kind']}, {f['ingredient']}): {f['severity_reason']}. Edit note: \"{f['edit_note']}\"")
    return "\n".join(lines) + "\n"


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1))
