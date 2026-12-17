"""The merge gate: compare a run against absolute thresholds and the committed baseline."""
from __future__ import annotations

DEFAULT_GATE = {
    "min_pass_rate": 0.80,        # absolute floor
    "max_pass_rate_drop": 0.05,   # allowed drop versus baseline
    "min_judge_score": None,      # absolute floor for the judge average (only when a judge is enabled)
    "max_judge_drop": 0.30,
    "max_regressions": 0,         # cases that passed in the baseline but fail now
}


def baseline_from_report(report: dict) -> dict:
    return {
        "suite": report["suite"],
        "model": report["model"],
        "prompt_hash": report["prompt_hash"],
        "n": report["n"],
        "pass_rate": report["pass_rate"],
        "judge_avg": report["judge_avg"],
        "cases": {c["id"]: c["passed"] for c in report["cases"]},
    }


def evaluate_gate(report: dict, suite_config: dict, baseline: dict | None) -> dict:
    cfg = {**DEFAULT_GATE, **(suite_config.get("gate") or {})}
    reasons: list[str] = []

    if report["errors"] == report["n"]:
        reasons.append(f"every case errored ({report['errors']}/{report['n']}); the backend is unreachable or misconfigured")

    if report["pass_rate"] < cfg["min_pass_rate"]:
        reasons.append(f"pass rate {report['pass_rate']:.0%} is below the minimum {cfg['min_pass_rate']:.0%}")

    judge_avg = report["judge_avg"]
    if judge_avg is not None and cfg["min_judge_score"] is not None and judge_avg < cfg["min_judge_score"]:
        reasons.append(f"judge average {judge_avg:.2f} is below the minimum {cfg['min_judge_score']:.2f}")

    regressions: list[str] = []
    if baseline:
        drop = baseline["pass_rate"] - report["pass_rate"]
        if drop > cfg["max_pass_rate_drop"] + 1e-9:
            reasons.append(f"pass rate dropped {drop:.0%} vs baseline ({baseline['pass_rate']:.0%} -> {report['pass_rate']:.0%})")
        if judge_avg is not None and baseline.get("judge_avg") is not None:
            jdrop = baseline["judge_avg"] - judge_avg
            if jdrop > cfg["max_judge_drop"] + 1e-9:
                reasons.append(f"judge average dropped {jdrop:.2f} vs baseline ({baseline['judge_avg']:.2f} -> {judge_avg:.2f})")
        was_passing = {cid for cid, ok in (baseline.get("cases") or {}).items() if ok}
        regressions = [c["id"] for c in report["cases"] if c["id"] in was_passing and not c["passed"]]
        if len(regressions) > cfg["max_regressions"]:
            reasons.append(f"{len(regressions)} regression(s): cases that passed in the baseline now fail ({', '.join(regressions[:8])})")

    return {
        "passed": not reasons,
        "reasons": reasons,
        "regressions": regressions,
        "had_baseline": baseline is not None,
        "thresholds": cfg,
    }
