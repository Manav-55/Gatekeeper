"""gatekeeper-evals: run suites, gate a prompt change, record baselines, publish prompts.

Environment:
  EVAL_BASE_URL      OpenAI-compatible base URL (default http://localhost:9000/v1 = the bundled mock)
                     point it at the gateway (http://localhost:8080/v1) to evaluate through Gatekeeper
  EVAL_API_KEY       tenant API key when going through the gateway
  EVAL_MODEL         override the model named in prompt.yaml
  EVAL_JUDGE_MODEL   model used as judge (defaults to the model under test)
  EVAL_CONCURRENCY   parallel model calls (default 4)

Exit codes: 0 = gate passed, 1 = gate failed (block the merge), 2 = usage or infrastructure error.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

import httpx

from .client import client_from_env
from .gate import baseline_from_report, evaluate_gate
from .report import write_outputs
from .runner import run_suite
from .suite import discover, load_suite

DEFAULT_SUITES = Path(__file__).resolve().parents[1] / "suites"
DEFAULT_REPORTS = Path(__file__).resolve().parents[1] / "reports"


async def _run(args) -> tuple[list[dict], int]:
    suites_dir = Path(args.suites)
    dirs = discover(suites_dir, args.suite)
    if args.prompt_file and len(dirs) != 1:
        raise ValueError("--prompt-file needs exactly one --suite")
    llm = client_from_env()
    reports: list[dict] = []
    try:
        for d in dirs:
            suite = load_suite(d, Path(args.prompt_file) if args.prompt_file else None)
            report = await run_suite(
                suite, llm, os.getenv("EVAL_MODEL") or None, os.getenv("EVAL_JUDGE_MODEL") or None,
                int(os.getenv("EVAL_CONCURRENCY", "4")),
            )
            report["gate"] = evaluate_gate(report, suite.config, suite.baseline)
            reports.append(report)
            verdict = "PASS" if report["gate"]["passed"] else "FAIL"
            judge = f", judge {report['judge_avg']:.2f}" if report["judge_avg"] is not None else ""
            print(f"[{verdict}] {suite.name}: {report['passed']}/{report['n']} cases pass ({report['pass_rate']:.0%}{judge}), "
                  f"{len(report['gate']['regressions'])} regression(s) vs baseline")
            for reason in report["gate"]["reasons"]:
                print(f"        - {reason}")
    finally:
        await llm.aclose()
    infra_failure = any(r["errors"] == r["n"] for r in reports)
    return reports, 2 if infra_failure else 0


def cmd_run(args) -> int:
    reports, code = asyncio.run(_run(args))
    path = write_outputs(reports, Path(args.report_dir))
    print(f"report written to {path}")
    if code:
        return code
    if args.no_gate:
        return 0
    return 0 if all(r["gate"]["passed"] for r in reports) else 1


def cmd_baseline(args) -> int:
    reports, code = asyncio.run(_run(args))
    if code:
        return code
    for r in reports:
        if r["errors"]:
            print(f"refusing to record a baseline for {r['suite']}: {r['errors']} case(s) errored", file=sys.stderr)
            return 2
        target = Path(args.suites) / r["suite"] / "baseline.json"
        target.write_text(json.dumps(baseline_from_report(r), indent=2) + "\n", encoding="utf-8")
        print(f"wrote {target}")
    print("Review the diff, then commit baseline.json together with the prompt change.")
    return 0


def cmd_publish(args) -> int:
    """Register each suite's prompt as a new version in the gateway (run after the gate has passed on main)."""
    url = os.getenv("GATEKEEPER_URL", "").rstrip("/")
    token = os.getenv("GATEKEEPER_ADMIN_TOKEN", "")
    if not url or not token:
        print("set GATEKEEPER_URL and GATEKEEPER_ADMIN_TOKEN", file=sys.stderr)
        return 2
    note = f"git {os.getenv('GITHUB_SHA', 'manual')[:7]}"
    failures = 0
    for d in discover(Path(args.suites), args.suite):
        suite = load_suite(d)
        p = suite.prompt
        tenant = p.get("tenant")
        if not tenant:
            print(f"skip {suite.name}: prompt.yaml has no 'tenant'", file=sys.stderr)
            failures += 1
            continue
        # PROMPT_MODEL_HINT lets a deployment with a different catalog (e.g. Bedrock) override the model named in prompt.yaml
        body = {"name": p["name"], "system": p.get("system", ""), "user": p["user"], "params": p.get("params") or {},
                "model_hint": os.getenv("PROMPT_MODEL_HINT") or p.get("model"), "note": note, "activate": True}
        resp = httpx.post(f"{url}/admin/tenants/{tenant}/prompts", json=body, headers={"Authorization": f"Bearer {token}"}, timeout=30)
        if resp.status_code >= 400:
            print(f"FAILED {tenant}/{p['name']}: {resp.status_code} {resp.text[:200]}", file=sys.stderr)
            failures += 1
        else:
            out = resp.json()
            print(f"published {tenant}/{p['name']} v{out['version']} ({'new version' if out['created'] else 'unchanged'}), active")
    return 2 if failures else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gatekeeper-evals", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, fn, helptext in (
        ("run", cmd_run, "run suites and apply the gate"),
        ("baseline", cmd_baseline, "run suites and record baseline.json for each"),
        ("publish", cmd_publish, "publish prompts to the gateway"),
    ):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("--suites", default=str(DEFAULT_SUITES), help="directory containing suite folders")
        p.add_argument("--suite", action="append", help="only this suite (repeatable)")
        if name != "publish":
            p.add_argument("--prompt-file", help="evaluate this prompt yaml instead of the suite's prompt.yaml (single suite)")
        if name == "run":
            p.add_argument("--report-dir", default=str(DEFAULT_REPORTS))
            p.add_argument("--no-gate", action="store_true", help="always exit 0 (report only)")
        p.set_defaults(func=fn)
    args = parser.parse_args(argv)
    if args.command == "baseline":
        args.report_dir = str(DEFAULT_REPORTS)
    try:
        return args.func(args)
    except (ValueError, FileNotFoundError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
