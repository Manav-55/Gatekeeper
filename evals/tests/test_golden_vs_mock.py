"""End-to-end (offline) check of the shipped suites against the bundled mock backend.

This proves the demo story without any network: the shipped prompts pass the gate, and each
deliberately broken example prompt is blocked. It needs `fastapi` only because the mock module imports it.
"""
import importlib.util
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from gatekeeper_evals.gate import evaluate_gate  # noqa: E402
from gatekeeper_evals.runner import run_suite  # noqa: E402
from gatekeeper_evals.suite import discover, load_suite  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SUITES = ROOT / "evals" / "suites"
EXAMPLES = ROOT / "evals" / "examples"

_spec = importlib.util.spec_from_file_location("mock_llm_app", ROOT / "mock-llm" / "app.py")
mock = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mock)


class MockLLM:
    async def chat(self, model, messages, temperature=0.0, max_tokens=None):
        return mock.generate(messages)


async def evaluate(name, prompt_file=None):
    suite = load_suite(SUITES / name, prompt_file)
    report = await run_suite(suite, MockLLM(), model="qwen-local")
    report["gate"] = evaluate_gate(report, suite.config, suite.baseline)
    return report


def test_suites_load():
    names = [p.name for p in discover(SUITES)]
    assert names == ["article-summarizer", "ticket-classifier"]
    for p in discover(SUITES):
        suite = load_suite(p)
        assert suite.cases and suite.baseline is not None
        assert set(suite.baseline["cases"]) == {c["id"] for c in suite.cases}, "baseline.json is out of sync with golden.jsonl"


@pytest.mark.parametrize("name", ["ticket-classifier", "article-summarizer"])
async def test_shipped_prompts_pass_the_gate(name):
    report = await evaluate(name)
    failing = [(c["id"], c["output"], c["checks"], c["judge"]) for c in report["cases"] if not c["passed"]]
    assert report["gate"]["passed"], (report["gate"]["reasons"], failing)
    assert report["pass_rate"] == 1.0


async def test_dropping_the_json_instruction_is_blocked():
    report = await evaluate("ticket-classifier", EXAMPLES / "ticket-classifier.no-json.yaml")
    assert not report["gate"]["passed"]
    assert len(report["gate"]["regressions"]) == 15


async def test_renaming_a_label_is_blocked_with_exact_regressions():
    report = await evaluate("ticket-classifier", EXAMPLES / "ticket-classifier.label-drift.yaml")
    assert not report["gate"]["passed"]
    assert report["gate"]["regressions"] == ["feat-1", "feat-2", "feat-3"]


async def test_creative_prompt_is_blocked_by_checks_and_judge():
    report = await evaluate("article-summarizer", EXAMPLES / "article-summarizer.hallucinating.yaml")
    assert not report["gate"]["passed"]
    assert report["judge_avg"] is not None and report["judge_avg"] < 4.0
