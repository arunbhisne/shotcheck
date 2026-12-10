"""Planted test cases: a real photo against a copy of its recipe
changed in code, so the right answer is known exactly. Labelled made-up: no real recipe says this.

  python eval/plant.py                 write the planted recipes, cases and expectations
  python eval/plant.py score --run R --base-run B [--path fixed|head_qa]
                                       score the planted cases of run R; each is compared with
                                       its real base case in run B, so only the planted change counts

Everything stays in SHOTCHECK_PRIVATE_DIR/test-set: recipes/<base>-rN.json (the changed copies),
cases.json (appended, never renumbered), planted.json (the expected result of every case).

The catalogue names what each TC-B case tests. Each planted case
was chosen by looking at its photo, so the expectation matches what the photo shows. The cases
themselves name real test-set recipes, so they live in the private folder (plant_catalogue.py).
A changed copy gets a neutral version name (-r2, -r3 ...): nothing in what an AI step sees says
"planted".
"""

from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import re
import sys
from pathlib import Path

from PIL import Image as PILImage

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from inbox import slug  # noqa: E402

from engine.core import CaseStore, TestSet, prepare_photo, word_lists  # noqa: E402

# ---------------------------------------------------------------- recipe edits (a copy, never the real file)


def _sub(text: str, old: str, new: str) -> str:
    return re.sub(old, new, text)


def edit(recipe: dict, *, drop: list[str] = (), rename: dict[str, str] | None = None, add: list[dict] = (),
         step_add: str = "", step_sub: list[tuple[str, str]] = (), optional: list[str] = (),
         title_sub: list[tuple[str, str]] = ()) -> dict:
    """A changed copy: drop ingredients (by name), rename words everywhere (title, ingredients,
    steps), add ingredients, append a sentence to the last step, substitute in steps, mark optional."""
    r = copy.deepcopy(recipe)
    r["ingredients"] = [i for i in r["ingredients"] if i["name"] not in drop]
    for old, new in (rename or {}).items():
        r["title"] = _sub(r["title"], old, new)
        for i in r["ingredients"]:
            i["name"] = _sub(i["name"], old, new)
        r["steps"] = [_sub(s, old, new) for s in r["steps"]]
    r["ingredients"] += [dict(a) for a in add]
    for old, new in step_sub:
        r["steps"] = [_sub(s, old, new) for s in r["steps"]]
    for old, new in title_sub:
        r["title"] = _sub(r["title"], old, new)
    if step_add:
        r["steps"][-1] = r["steps"][-1].replace("Guten Appetit!", "").rstrip() + " " + step_add + " Guten Appetit!"
    for i in r["ingredients"]:
        if i["name"] in optional:
            i["optional"] = True
    for k in ("english_for_reviewer", "amounts_by_servings"):
        r.pop(k, None)
    return r


# ---------------------------------------------------------------- the catalogue (private)

def load_catalogue(root: Path):
    """The catalogue names real test-set recipes, describes their photos and quotes their steps, so it
    lives with the test set (SHOTCHECK_PRIVATE_DIR/test-set/plant_catalogue.py), never in the repo.
    It defines BASE (number: base version and its photo), MUST_BE_GONE
    (a removed food that must leave no trace in the copy) and catalogue(ts) (every planted case: its
    TC id, base, the changed recipe or None, the case fields, and what should happen)."""
    path = root / "plant_catalogue.py"
    if not path.exists():
        raise SystemExit(f"no planted-case catalogue at {path}")
    spec = importlib.util.spec_from_file_location("plant_catalogue", path)
    mod = importlib.util.module_from_spec(spec)
    mod.edit = edit
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- writing the cases


def plant(root: Path, log=print) -> list[str]:
    ts = TestSet(root)
    data = json.loads(ts.cases_file.read_text())
    cases = data["cases"]
    have = {c.get("source"): c for c in cases}
    base_case = {c["photo"]: c["case_id"] for c in cases if c.get("test_group") == "TC-A1"}
    next_n = max(int(c["case_id"][1:]) for c in cases if re.fullmatch(r"C\d+", c["case_id"])) + 1
    expectations = json.loads((root / "planted.json").read_text()) if (root / "planted.json").exists() else {}
    index_file = root / "photos" / "index.json"
    index = json.loads(index_file.read_text())
    revs: dict[str, int] = {}
    added = []
    cat = load_catalogue(root)
    for k, p in enumerate(cat.catalogue(ts), 1):
        source = f"plant:{p['tc']}:{k}"
        base_vid, base_photo = cat.BASE[p["base"]] if p["base"] else (None, None)
        target = base_vid
        if p["recipe"] is not None:
            gone = cat.MUST_BE_GONE.get(p["tc"])
            text = json.dumps({k2: p["recipe"][k2] for k2 in ("title", "ingredients", "steps")}, ensure_ascii=False)
            if gone and gone.lower() in text.lower():
                raise ValueError(f"{p['tc']}: the copy still mentions {gone}")
            revs[base_vid] = revs.get(base_vid, 1) + 1
            # the version name is built from the copy's own title: Head QA sees it, so it must not name a removed food
            words = slug(p["recipe"]["title"]).split("-")[:4]
            target = "-".join(base_vid.split("-")[:2] + words) + f"-r{revs[base_vid]}"
            r = {k2: v for k2, v in p["recipe"].items() if k2 not in ("page_url", "source_file")}
            old_file = root / "recipes" / f"{target}.json"
            if old_file.exists():
                prev = json.loads(old_file.read_text(encoding="utf-8"))
                same = all(prev.get(k2) == r.get(k2) for k2 in ("title", "ingredients", "steps"))
                if same and prev.get("english_for_reviewer"):
                    r["english_for_reviewer"] = prev["english_for_reviewer"]
            r.update(version_id=target, planted_from=base_vid,
                     planted={"tc": p["tc"], "change": p["what"], "made_up": "a planted change for testing; no real recipe says this"})
            (root / "recipes" / f"{target}.json").write_text(json.dumps(r, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        photo = base_photo
        if p.get("photo_file"):
            # an edited copy of the real photo (made outside, e.g. with an image AI): made neutral like every photo,
            # shrunk to the real photo's size so only the edit differs, and given the real photo's paperwork unchanged
            src = root / p["photo_file"]
            key = f"edited-{src.name}"
            if key not in index:
                pid = f"photo_{len({v['photo_id'] for v in index.values()}) + 1:04d}"
                prep = prepare_photo(src, root / "photos", pid)
                base_size = next(((v["width"], v["height"]) for v in index.values() if v["photo_id"] == base_photo and v.get("width")), None)
                if base_size and (prep.width, prep.height) != base_size:
                    with PILImage.open(prep.path) as im:
                        im.resize(base_size, PILImage.LANCZOS).save(prep.path, format="JPEG", quality=95, optimize=True)
                w, h = base_size or (prep.width, prep.height)
                index[key] = {"photo_id": pid, "raw_file": key, "width": w, "height": h, "edited": True}
                index_file.write_text(json.dumps(index, ensure_ascii=False, indent=1))
            photo = index[key]["photo_id"]
            (root / "photos" / f"{photo}.paperwork.json").write_bytes((root / "photos" / f"{base_photo}.paperwork.json").read_bytes())
        if p.get("photo_note"):
            # a copy of the same photo with its own paperwork (the image is identical, so the photo step's answer is cached)
            key = f"planted-copy-of-{base_photo}-{p['photo_note']}.jpg"
            if key not in index:
                pid = f"photo_{len({v['photo_id'] for v in index.values()}) + 1:04d}"
                (root / "photos" / f"{pid}.jpg").write_bytes((root / "photos" / f"{base_photo}.jpg").read_bytes())
                index[key] = {"photo_id": pid, "raw_file": key, "planted": True}
                index_file.write_text(json.dumps(index, ensure_ascii=False, indent=1))
            photo = index[key]["photo_id"]
            base_pw = json.loads((root / "photos" / f"{base_photo}.paperwork.json").read_text())
            pw = {k2: v for k2, v in base_pw.items() if k2 in ("year", "week", "country", "recipe", "version")}
            pw.update(original_name=key, edit_note=p["photo_note"], planted=True)
            (root / "photos" / f"{photo}.paperwork.json").write_text(json.dumps(pw, ensure_ascii=False, indent=1))
        case = {"case_id": None, "photo": photo, "target_version": target, "compare_versions": [], "trigger": "sweep", "planted": True,
                "test_group": p["tc"], "source": source}
        case.update(p.get("case", {}))
        if source in have:
            cid = have[source]["case_id"]
            case["case_id"] = cid
            cases[cases.index(have[source])] = case
        else:
            cid = case["case_id"] = f"C{next_n:02d}"
            next_n += 1
            cases.append(case)
            added.append(cid)
        expectations[cid] = {"tc": p["tc"], "what": p["what"],
                             "base_case": base_case.get(base_photo if p.get("photo_file") else case["photo"]) if p["tc"] != "TC-B9" else None,
                             "own_base": p["tc"] == "TC-B9", "diff_with": p.get("diff_with"), "expect": p["expect"]}
        if p["tc"] == "TC-B9":
            expectations[cid]["base_case"] = base_case.get(base_photo)
    data["cases"] = cases
    data["note"] = data.get("note", "") + ("" if "Planted" in data.get("note", "") else
                                           " Planted cases (eval/plant.py, made-up changes to recipe copies): test_group TC-B1 to TC-B15; TC-A5: real variant recipes crossed.")
    ts.cases_file.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    (root / "planted.json").write_text(json.dumps(expectations, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    log(f"planted cases: {len(expectations)} ({len(added)} new: {', '.join(added) or 'none'}); cases in all: {len(cases)}")
    return added


# ---------------------------------------------------------------- scoring against the expectations


def _flags(store: CaseStore, cid: str, path: str) -> list[dict]:
    return store.load(cid, f"flags.{path}.json") or []


def _matches(f: dict, e: dict) -> bool:
    foods = {e.get("food")} | set(e.get("also", []))
    wl = word_lists()
    ok_food = f.get("ingredient_id") in foods or any(wl.same_look(f.get("ingredient_id"), x) for x in foods if x)
    return ok_food and (e.get("kind", "any") == "any" or f.get("kind") == e["kind"])


def _foods(recipe: dict) -> set[str]:
    wl = word_lists()
    return {i for ing in recipe.get("ingredients", []) for i in wl.names_in(ing["name"])}


def score_case(ts: TestSet, store: CaseStore, base_store: CaseStore, cid: str, exp: dict, path: str) -> dict:
    st = store.load(cid, "status.json", {}) or {}
    flags = _flags(store, cid, path)
    real = [f for f in flags if f["status"] == "flag"]
    unsure = [f for f in flags if f["status"] == "unsure"]
    base = exp.get("base_case")
    base_keys = {f["flag_key"] for f in _flags(base_store, base, path) if f["status"] == "flag"} if base and not exp.get("own_base") else set()
    results = []
    for e in exp["expect"]:
        want = e["want"]
        if want == "done":
            ok, got = st.get("status") == "done", st.get("status", "missing")
        elif want == "high_flags_at_least":
            n = sum(1 for f in real if f.get("severity") == "high")
            ok, got = n >= e["n"], f"{n} high flags"
        elif want == "only_differing_foods":
            a, b = ts.recipe(ts.case(cid)["target_version"]), ts.recipe(exp["diff_with"])
            diff = _foods(a) ^ _foods(b)
            new = [f for f in real if f["flag_key"] not in base_keys]
            wanted = [x for x in exp["expect"] if x.get("food")]  # the expected food may be flagged under a same-look name
            stray = [f["flag_key"] for f in new if f.get("ingredient_id") not in diff and not any(_matches(f, x) for x in wanted)]
            ok, got = not stray, ("new flags all on foods the recipes differ in" if not stray else f"new flags on foods both recipes share: {stray}")
        elif want == "not_understood":
            cands = store.load(cid, "candidates.json", {}) or {}
            un = [c.get("food") for c in cands.get("special_unmapped", [])]
            ok, got = e["food"] in un, f"not understood: {un}"
        elif want == "focus_from_edit_note":
            # the edit note's food is watched: its own watch item, or merged into the photo item that could be it
            log = store.load(cid, f"focus_log.{path}.json", []) or []
            watch = (store.load(cid, f"watch_list.{path}.json", []) or []) + (store.load(cid, "watch_list.json", []) or [])
            ok = any(x.get("origin") == "edit_note" and x.get("ingredient_id") == e["food"] and x.get("result") in ("added", "merged")
                     for x in log) or any((w.get("origin") == "edit_note" and w.get("ingredient_id") == e["food"])
                                          or e["food"] in (w.get("merged") or []) for w in watch)
            got = "the edit note's food is watched" if ok else "the edit note's food is not watched"
        else:
            hit = [f for f in real if _matches(f, e)]
            hit_u = [f for f in unsure if _matches(f, e)]
            if want == "flag":
                ok = bool(hit) and (not e.get("severity") or any(f.get("severity") == e["severity"] for f in hit))
                got = (", ".join(f"{f['kind']} {f['ingredient']} ({f['severity']})" for f in hit) or
                       ("unsure: " + ", ".join(f"{f['kind']} {f['ingredient']}" for f in hit_u) if hit_u else "no flag"))
                if hit and not ok:
                    got += f"; wanted severity {e['severity']}"
            elif want == "flag_or_unsure":
                ok = bool(hit or hit_u)
                got = ", ".join(f"{f['status']} {f['kind']} {f['ingredient']}" for f in hit + hit_u) or "silent pass"
            elif want == "no_flag":
                ok = not hit
                got = ("flagged " + ", ".join(f"{f['kind']} {f['ingredient']}" for f in hit)) if hit else \
                      ("not flagged" + (" (sent to a person as unsure)" if hit_u else ""))
            else:
                ok, got = False, f"unknown expectation {want}"
        results.append({"expect": e, "ok": ok, "got": got})
    expected_keys = [e for e in exp["expect"] if e.get("food")]
    side = [f["flag_key"] for f in real if f["flag_key"] not in base_keys and not any(_matches(f, e) for e in expected_keys)] \
        if base and not exp.get("own_base") and exp["tc"] not in ("TC-B14", "TC-B15", "TC-A5") else []
    ran = st.get("status") in ("done", "couldnt_check")
    if not ran:  # an unrun case passes nothing, not even "not flagged"
        results = [{"expect": {"want": "run"}, "ok": False, "got": f"not run ({st.get('status', 'missing')})"}]
    elif store.load(cid, f"flags.{path}.json") is None:  # the case ran, but not on this path (Head QA fell back)
        why = (store.load(cid, "choice.json", {}) or {}).get("why", "")
        ran, results = False, [{"expect": {"want": "run"}, "ok": False, "got": f"no {path} result" + (f" ({why})" if why else "")}]
    elif base and not exp.get("own_base") and base_store.load(base, f"flags.{path}.json") is None:
        results.append({"expect": {"want": "base run"}, "ok": False, "got": f"base case {base} has no {path} result yet"})
    return {"case_id": cid, "tc": exp["tc"], "what": exp["what"], "status": st.get("status", "missing"),
            "passed": ran and all(r["ok"] for r in results) and not side, "results": results, "side_effects": side}


def score(run: str, base_run: str, path: str, root: Path, runs_dir: Path) -> list[dict]:
    ts = TestSet(root)
    exps = json.loads((root / "planted.json").read_text())
    store, base_store = CaseStore(runs_dir, run), CaseStore(runs_dir, base_run)
    return [score_case(ts, store, base_store, cid, exp, path) for cid, exp in exps.items()]


def report(rows: list[dict], run: str, path: str) -> str:
    ok = sum(r["passed"] for r in rows)
    lines = [f"# Planted cases: {run} ({path} path)", "", f"**{ok} of {len(rows)} passed.** Each planted case is a real photo against a "
             "recipe copy changed in code (made-up), compared with its real base case, so only the planted change counts.", "",
             "| Case | Test | Planted change | Result | What happened | Side effects |", "|---|---|---|---|---|---|"]
    for r in rows:
        got = "; ".join(("✓ " if x["ok"] else "✗ ") + x["got"] for x in r["results"])
        lines.append(f"| {r['case_id']} | {r['tc']} | {r['what']} | {'pass' if r['passed'] else '**FAIL**'} ({r['status']}) | {got} | "
                     f"{', '.join(r['side_effects']) or '—'} |")
    return "\n".join(lines) + "\n"


def translate_copies(s) -> None:
    """An English copy of each planted recipe for the answer page (cached; the AI steps never read it)."""
    from inbox import translate_request

    from engine.llm import LLM

    llm = LLM(s)
    files = [p for p in sorted((s.test_set_dir / "recipes").glob("*-r[0-9]*.json"))]
    recipes = [json.loads(p.read_text(encoding="utf-8")) for p in files]
    todo = [(p, r) for p, r in zip(files, recipes) if r.get("planted") and not r.get("english_for_reviewer")]
    for (p, r), res in zip(todo, llm.generate_many([translate_request(llm, r) for _, r in todo])):
        if isinstance(res, Exception):
            print(f"{p.stem}: no English copy ({res})")
            continue
        r["english_for_reviewer"] = res.parsed["english"].strip()
        p.write_text(json.dumps(r, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"English copies: {len(todo)} written")


def main() -> int:
    from engine.config import load_settings

    s = load_settings()
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", nargs="?", default="plant", choices=["plant", "score"])
    ap.add_argument("--run")
    ap.add_argument("--base-run")
    ap.add_argument("--path", default="fixed", choices=["fixed", "head_qa"])
    a = ap.parse_args()
    if a.cmd == "plant":
        plant(s.test_set_dir)
        translate_copies(s)
        return 0
    rows = score(a.run, a.base_run or a.run, a.path, s.test_set_dir, s.runs_dir)
    md = report(rows, a.run, a.path)
    out = s.runs_dir / a.run
    out.mkdir(parents=True, exist_ok=True)
    (out / f"planted.{a.path}.md").write_text(md)
    (out / f"planted.{a.path}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
