"""Run one suite: render the prompt for every golden case, call the model, score, aggregate."""
from __future__ import annotations

import asyncio
from statistics import mean

from .checks import check_name, run_check
from .client import LLM, LLMError
from .judge import build_judge_messages, parse_judge
from .suite import Suite, render


async def _run_case(
    suite: Suite, case: dict, llm: LLM, model: str, judge_model: str, sem: asyncio.Semaphore
) -> dict:
    prompt, params = suite.prompt, suite.prompt.get("params") or {}
    result: dict = {"id": case["id"], "passed": False, "checks": {}, "judge": None, "output": "", "error": None}
    async with sem:
        try:
            variables = {"input": case["input"], **{k: str(v) for k, v in (case.get("vars") or {}).items()}}
            messages = []
            if prompt.get("system"):
                messages.append({"role": "system", "content": render(prompt["system"], variables)})
            messages.append({"role": "user", "content": render(prompt["user"], variables)})
            output = await llm.chat(model, messages, params.get("temperature", 0.0), params.get("max_tokens"))
            result["output"] = output
        except (LLMError, KeyError) as exc:
            result["error"] = str(exc)
            return result

        for spec in suite.config.get("checks", []):
            ok, detail = run_check(spec, output, case)
            result["checks"][check_name(spec)] = {"ok": ok, "detail": detail}
        deterministic_ok = all(c["ok"] for c in result["checks"].values())

        judge_cfg = suite.config.get("judge") or {}
        judge_ok = True
        if judge_cfg.get("enabled"):
            reference = str(((case.get("expected") or {}).get("reference")) or "")
            try:
                raw = await llm.chat(
                    judge_model, build_judge_messages(judge_cfg.get("rubric", "Judge overall quality."), case["input"], reference, output),
                    0.0, 200,
                )
                score, reason = parse_judge(raw)
            except LLMError as exc:
                score, reason = None, f"judge call failed: {exc}"
            result["judge"] = {"score": score, "reason": reason}
            judge_ok = score is not None and score >= judge_cfg.get("min_case_score", 4)

        result["passed"] = deterministic_ok and judge_ok
    return result


async def run_suite(suite: Suite, llm: LLM, model: str | None = None, judge_model: str | None = None, concurrency: int = 4) -> dict:
    model = model or suite.prompt.get("model") or "auto"
    judge_model = judge_model or model
    sem = asyncio.Semaphore(concurrency)
    cases = await asyncio.gather(*[_run_case(suite, c, llm, model, judge_model, sem) for c in suite.cases])

    n = len(cases)
    scores = [c["judge"]["score"] for c in cases if c["judge"] and c["judge"]["score"] is not None]
    check_names = {name for c in cases for name in c["checks"]}
    return {
        "suite": suite.name,
        "tenant": suite.prompt.get("tenant"),
        "prompt_name": suite.prompt["name"],
        "prompt_hash": suite.prompt_hash,
        "model": model,
        "judge_model": judge_model if (suite.config.get("judge") or {}).get("enabled") else None,
        "n": n,
        "passed": sum(1 for c in cases if c["passed"]),
        "errors": sum(1 for c in cases if c["error"]),
        "pass_rate": sum(1 for c in cases if c["passed"]) / n,
        "judge_avg": mean(scores) if scores else None,
        "checks": {
            name: sum(1 for c in cases if c["checks"].get(name, {}).get("ok")) / n for name in sorted(check_names)
        },
        "cases": cases,
    }
