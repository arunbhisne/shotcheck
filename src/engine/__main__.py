"""Command line: `python -m engine <command>`.

`smoke` sends one tiny message to Gemini and
prints what it cost, to prove the sign-in, the model name and the money meter work.
"""

from __future__ import annotations

import argparse
import sys

from .config import load_settings
from .llm import LLM, Request


def cmd_smoke(args) -> int:
    s = load_settings()
    llm = LLM(s)
    model = args.model or s.model_vision
    print(f"project={s.project} location={s.location} model={model}")
    print(f"spent so far: ${llm.budget.spent():.4f} of ${s.budget_usd:.2f}")
    res = llm.generate(
        Request(
            purpose="smoke",
            model=model,
            prompt_name="smoke",
            prompt_version="v1",
            system="",
            parts=[f"Reply with one word: OK. (check {args.nonce})"],
            schema={"type": "object", "properties": {"word": {"type": "string"}}, "required": ["word"]},
            thinking="low",
        )
    )
    print(f"answer: {res.parsed}  usage: {res.usage}")
    print(f"cost: ${res.cost_usd:.5f} ({res.cost_usd * 100:.3f} cents)  seconds: {res.seconds:.1f}  cache hit: {res.cache_hit}")
    print(f"spent now: ${llm.budget.spent():.4f} of ${s.budget_usd:.2f}")
    return 0


def cmd_run(args) -> int:
    from .core import TestSet
    from .fixed_path import run_fixed

    s = load_settings()
    llm = LLM(s)
    ts = TestSet(s.test_set_dir)
    if args.path != "fixed":
        print("Only --path fixed runs from the command line; the Head QA runs in n8n.")
        return 2
    ids = [c.strip() for c in args.cases.split(",")] if args.cases else None
    print(f"run {args.run}: fixed path, spent so far ${llm.budget.spent():.4f} of ${s.budget_usd:.2f}")
    summary = run_fixed(llm, ts, args.run, ids)
    done = [c for c in summary["cases"] if c["status"] == "done"]
    print(f"done {len(done)}, couldn't check {sum(1 for c in summary['cases'] if c['status'] == 'couldnt_check')}, "
          f"not run {sum(1 for c in summary['cases'] if c['status'] == 'not_run')}; spent in total ${summary['spent_total_usd']:.4f}")
    return 0 if not summary["money_stop"] else 3


def cmd_serve(args) -> int:
    import uvicorn

    from .api import create_app

    s = load_settings()
    app = create_app(s)
    app.state.live.start()  # checks a restart left half-way start again
    app.state.live.watch_inbox()
    print(f"Open http://{s.engine_host}:{args.port or s.engine_port}/ (only this computer can reach it)")
    print(f"Inbox folder: {app.state.live.inbox} (a photo and a same-named .txt recipe become a check)")
    uvicorn.run(app, host=s.engine_host, port=args.port or s.engine_port, log_level="warning")
    return 0


def cmd_build_workflows(args) -> int:
    import json
    from pathlib import Path

    from .api import check_workflow, child_workflow, live_workflow, parent_workflow
    from .config import REPO_DIR

    import dataclasses

    # the repo copy is public: it names a placeholder, never this machine's Google Cloud project
    s = dataclasses.replace(load_settings(), project="your-gcp-project")
    out = REPO_DIR / "workflows"
    out.mkdir(exist_ok=True)
    child = child_workflow(s)
    probs = check_workflow(child, s)
    if probs:
        print("generated child workflow fails its own check:", *probs, sep="\n- ")
        return 1
    (out / "check-one-case.json").write_text(json.dumps(child, indent=1, ensure_ascii=False))
    (out / "photo-check.json").write_text(json.dumps(parent_workflow(s, args.run, args.mode), indent=1, ensure_ascii=False))
    (out / "check-photo-live.json").write_text(json.dumps(live_workflow(s), indent=1, ensure_ascii=False))
    print(f"wrote {out / 'check-one-case.json'}, {out / 'photo-check.json'} and {out / 'check-photo-live.json'} (run {args.run}, submit mode {args.mode})")
    return 0


def cmd_read_recipes(args) -> int:
    """Read every recipe version in the test set ahead of time (the answer cache keeps each
    sheet, so a photo check never waits for this step). --repeat reads again with fresh
    answers, to see how much two runs of one setting differ."""
    import dataclasses
    import json

    from .core import TestSet, recipe_request, sheet_from_result

    s = load_settings()
    llm = LLM(s)
    ts = TestSet(s.test_set_dir)
    versions = args.versions.split(",") if args.versions else sorted(p.stem for p in (ts.root / "recipes").glob("*.json"))
    model = args.model or s.model_recipe
    args.thinking = args.thinking or s.thinking_recipe
    label = args.label or f"{model}-{args.thinking}"
    print(f"reading {len(versions)} recipe versions on {model}, thinking {args.thinking}; spent so far ${llm.budget.spent():.4f}")
    for k in range(1, args.repeat + 1):
        salt = "" if k == 1 else f"repeat-{k}"
        reqs = [dataclasses.replace(recipe_request(llm, ts.recipe(v), model=model, thinking=args.thinking), cache_salt=salt)
                for v in versions]
        for v, res in zip(versions, llm.generate_many(reqs)):
            if isinstance(res, Exception):
                print(f"  run {k} {v}: FAILED {res}")
                continue
            sheet = sheet_from_result(res, ts.recipe(v))
            out = s.private_dir / "sheets" / label / f"run{k}"
            out.mkdir(parents=True, exist_ok=True)
            (out / f"{v}.json").write_text(json.dumps(sheet, ensure_ascii=False, indent=1))
            u = res.usage
            print(f"  run {k} {v}: {len(sheet['rows'])} rows, {res.seconds:.1f} s, ${res.cost_usd:.4f}, cache hit {res.cache_hit}, "
                  f"attempts {res.attempts}, thinking {u.get('thoughts_token_count')} / answer {u.get('candidates_token_count')} tokens, "
                  f"code notes {len(sheet['check_notes'])}")
    print(f"spent now ${llm.budget.spent():.4f}")
    return 0


def cmd_n8n_copy(args) -> int:
    """Import-ready copies for the local n8n, with its credential attached. They go to
    SHOTCHECK_PRIVATE_DIR/n8n, never into the repo (the credential ID is local)."""
    import json

    from .api import CHILD_ID, LIVE_ID, PARENT_ID, child_workflow, live_workflow, parent_workflow, with_credential

    s = load_settings()
    out = s.private_dir / "n8n"
    out.mkdir(parents=True, exist_ok=True)
    cred = {"id": args.credential_id, "name": args.credential_name}
    (out / "check-one-case.json").write_text(json.dumps(with_credential(child_workflow(s), cred), indent=1, ensure_ascii=False))
    (out / "photo-check.json").write_text(json.dumps(parent_workflow(s, args.run, args.mode, args.only), indent=1, ensure_ascii=False))
    (out / "check-photo-live.json").write_text(json.dumps(live_workflow(s), indent=1, ensure_ascii=False))
    # n8n 2 runs a sub-workflow only once it is published, and a running n8n applies the publication
    print(f"wrote {out}/check-one-case.json and photo-check.json for run {args.run}. Then:\n"
          f"  n8n import:workflow --input=<each file>\n  n8n publish:workflow --id={CHILD_ID} and --id={LIVE_ID}   (once; n8n must be running)\n"
          f"  N8N_RUNNERS_BROKER_PORT=5681 n8n execute --id={PARENT_ID}   (the port avoids the running n8n's)")
    return 0


def cmd_check_workflow(args) -> int:
    import json
    from pathlib import Path

    from .api import check_workflow

    probs = check_workflow(json.loads(Path(args.file).read_text()), load_settings())
    if probs:
        print("check-workflow FAILED:", *probs, sep="\n- ")
        return 1
    from .head_qa_tools import TOOL_NAMES

    print(f"check-workflow passed: the {len(TOOL_NAMES)} tool nodes match GET /tools/schema")
    return 0


def cmd_trace(args) -> int:
    """Read the trace. A run: write trace_index.jsonl (every decision of every case). A case: its timeline. A
    case and --flag: that flag followed back to the AI answers it stands on."""
    import json

    from .trace import explain, run_index, timeline

    run_dir = load_settings().runs_dir / args.run
    if not run_dir.is_dir():
        print(f"no run {args.run}")
        return 1
    if not args.case:
        out = run_index(run_dir)
        print(f"wrote {out} ({sum(1 for _ in out.open())} decisions)")
        return 0
    case_dir = run_dir / args.case
    if args.flag:
        print(json.dumps(explain(case_dir, args.flag, args.path), ensure_ascii=False, indent=1))
        return 0
    from datetime import datetime

    for e in timeline(case_dir):
        if args.all or e["step"] != "ai_call":
            at = datetime.fromisoformat(e["at"]).astimezone().strftime("%H:%M:%S")  # this computer's own time
            print(f"{e['n']:>4} {at} {e['step']:<10} {e['who']}: {e['what']}" + (f"  — {e['why']}" if e["why"] else ""))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="engine", description="ShotCheck engine")
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("smoke", help="one tiny Gemini call, to check sign-in, model and cost")
    sp.add_argument("--model", default=None)
    sp.add_argument("--nonce", default="1", help="change it to skip the cache")
    sp.set_defaults(fn=cmd_smoke)
    rp = sub.add_parser("run", help="run test cases through the check (fixed path) and save every result")
    rp.add_argument("--path", default="fixed", choices=["fixed"])
    rp.add_argument("--run", required=True, help="run ID, e.g. run-1")
    rp.add_argument("--cases", default=None, help="comma-separated case IDs (default: all)")
    rp.set_defaults(fn=cmd_run)
    sv = sub.add_parser("serve", help="start the local pages and the engine service")
    sv.add_argument("--port", type=int, default=None)
    sv.set_defaults(fn=cmd_serve)
    bw = sub.add_parser("build-workflows", help="write the n8n workflows from the engine's tool schema")
    bw.add_argument("--run", default="run-1")
    bw.add_argument("--mode", default="typed", choices=["typed", "derived"])
    bw.set_defaults(fn=cmd_build_workflows)
    rr = sub.add_parser("read-recipes", help="read every recipe version ahead of time (saved in the answer cache)")
    rr.add_argument("--model", default=None)
    # the same level a case run asks for, so reading ahead fills the cache the cases read from
    rr.add_argument("--thinking", default=None, choices=["low", "medium", "high"])
    rr.add_argument("--repeat", type=int, default=1, help="read again with fresh answers, to measure run-to-run spread")
    rr.add_argument("--versions", default=None, help="comma-separated version IDs (default: all)")
    rr.add_argument("--label", default=None, help="folder name under private/sheets/")
    rr.set_defaults(fn=cmd_read_recipes)
    nc = sub.add_parser("n8n-copy", help="write import-ready workflows for the local n8n (private folder)")
    nc.add_argument("--run", required=True)
    nc.add_argument("--mode", default="typed", choices=["typed", "derived"])
    nc.add_argument("--credential-id", required=True)
    nc.add_argument("--credential-name", required=True)
    nc.add_argument("--only", default=None, help="comma-separated case IDs (default: every case)")
    nc.set_defaults(fn=cmd_n8n_copy)
    cw = sub.add_parser("check-workflow", help="check an n8n child workflow against the tool schema")
    cw.add_argument("file")
    cw.set_defaults(fn=cmd_check_workflow)
    tr = sub.add_parser("trace", help="follow every step and decision: a run's index, a case's timeline, or one flag's chain")
    tr.add_argument("run")
    tr.add_argument("case", nargs="?")
    tr.add_argument("--flag", help="a flag ID, e.g. F1: follow it back to the AI answers")
    tr.add_argument("--path", choices=["fixed", "head_qa"], help="which path's flag (default: the one shown)")
    tr.add_argument("--all", action="store_true", help="also list every AI call")
    tr.set_defaults(fn=cmd_trace)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
