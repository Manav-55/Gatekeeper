import pytest

from gatekeeper_evals.checks import check_name, get_path, parse_json, run_check
from gatekeeper_evals.gate import baseline_from_report, evaluate_gate
from gatekeeper_evals.judge import JUDGE_MARKER, build_judge_messages, parse_judge

# ----------------------------------------------------------------------------- checks

def test_parse_json_accepts_fences_but_not_prose():
    assert parse_json('{"a": 1}') == {"a": 1}
    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json('Sure! Here you go: {"a": 1}') is None


def test_get_path():
    assert get_path({"expected": {"category": "bug"}}, "expected.category") == "bug"
    assert get_path({"expected": {}}, "expected.category") is None


def test_json_checks():
    case = {"expected": {"category": "bug"}}
    out = '{"category": "bug", "urgency": "low"}'
    assert run_check({"type": "json_valid"}, out, case)[0]
    assert run_check({"type": "json_field_in", "field": "urgency", "values": ["low", "high"]}, out, case)[0]
    assert run_check({"type": "json_field_equals", "field": "category", "expected_from": "expected.category"}, out, case)[0]
    ok, detail = run_check({"type": "json_field_equals", "field": "category", "expected_from": "expected.category"},
                           '{"category": "billing"}', case)
    assert not ok and "billing" in detail
    assert not run_check({"type": "json_valid"}, "not json", case)[0]


def test_text_checks():
    case = {"expected": {"keywords": ["ten minutes", "90 percent"]}}
    assert run_check({"type": "contains_all", "values_from": "expected.keywords"},
                     "Charges in under TEN MINUTES and keeps 90 percent.", case)[0]
    assert not run_check({"type": "contains_all", "values_from": "expected.keywords"}, "only ten minutes", case)[0]
    assert run_check({"type": "max_sentences", "value": 2}, "One. Two.", case)[0]
    assert not run_check({"type": "max_sentences", "value": 2}, "One. Two. Three.", case)[0]
    assert run_check({"type": "max_sentences", "value": 1}, "Costs $4.2 billion, up 12 percent.", case)[0]  # decimals are not sentence ends
    assert run_check({"type": "max_chars", "value": 5}, "12345", case)[0]
    assert not run_check({"type": "max_chars", "value": 4}, "12345", case)[0]
    assert run_check({"type": "not_contains_any", "values": ["as an ai"]}, "Here is the answer", case)[0]
    assert not run_check({"type": "regex_not_match", "pattern": r"\bTODO\b"}, "a TODO here", case)[0]


def test_unknown_check_type():
    with pytest.raises(ValueError):
        run_check({"type": "telepathy"}, "x", {})


def test_check_names():
    assert check_name({"type": "json_field_in", "field": "category"}) == "json_field_in:category"
    assert check_name({"type": "max_chars", "value": 3}) == "max_chars"
    assert check_name({"type": "max_chars", "name": "short"}) == "short"


# ----------------------------------------------------------------------------- gate

def make_report(passed_ids, failed_ids, judge_avg=None, errors=0):
    cases = [{"id": i, "passed": True} for i in passed_ids] + [{"id": i, "passed": False} for i in failed_ids]
    n = len(cases)
    return {"suite": "s", "model": "m", "prompt_hash": "h", "n": n, "errors": errors,
            "pass_rate": len(passed_ids) / n, "judge_avg": judge_avg, "cases": cases}


def test_gate_passes_when_nothing_changed():
    base = baseline_from_report(make_report(["a", "b", "c", "d"], []))
    gate = evaluate_gate(make_report(["a", "b", "c", "d"], []), {}, base)
    assert gate["passed"] and gate["regressions"] == []


def test_gate_blocks_regressions_and_drop():
    base = baseline_from_report(make_report(["a", "b", "c", "d"], []))
    gate = evaluate_gate(make_report(["a", "b"], ["c", "d"]), {"gate": {"min_pass_rate": 0.1}}, base)
    assert not gate["passed"]
    assert gate["regressions"] == ["c", "d"]
    assert any("dropped" in r for r in gate["reasons"])
    assert any("regression" in r for r in gate["reasons"])


def test_gate_only_counts_cases_that_used_to_pass():
    base = baseline_from_report(make_report(["a"], ["b"]))
    gate = evaluate_gate(make_report(["a"], ["b"]), {"gate": {"min_pass_rate": 0.4, "max_pass_rate_drop": 0.1}}, base)
    assert gate["passed"]      # b was already failing: not a regression


def test_gate_allows_configured_regressions():
    base = baseline_from_report(make_report(list("abcdefghij"), []))
    cfg = {"gate": {"max_regressions": 1, "max_pass_rate_drop": 0.2, "min_pass_rate": 0.5}}
    assert evaluate_gate(make_report(list("abcdefghi"), ["j"]), cfg, base)["passed"]
    assert not evaluate_gate(make_report(list("abcdefgh"), ["i", "j"]), cfg, base)["passed"]


def test_gate_absolute_floors_without_baseline():
    gate = evaluate_gate(make_report(["a"], ["b", "c"]), {"gate": {"min_pass_rate": 0.9}}, None)
    assert not gate["passed"] and not gate["had_baseline"]


def test_gate_judge_thresholds():
    base = baseline_from_report(make_report(["a", "b"], [], judge_avg=4.8))
    cfg = {"gate": {"min_judge_score": 4.0, "max_judge_drop": 0.3}}
    assert evaluate_gate(make_report(["a", "b"], [], judge_avg=4.6), cfg, base)["passed"]
    low = evaluate_gate(make_report(["a", "b"], [], judge_avg=3.9), cfg, base)
    assert not low["passed"] and len(low["reasons"]) == 2


def test_gate_fails_when_every_case_errored():
    gate = evaluate_gate(make_report([], ["a", "b"], errors=2), {}, None)
    assert not gate["passed"]


# ----------------------------------------------------------------------------- judge

def test_judge_messages_contain_marker_sections_and_json_template():
    msgs = build_judge_messages("Be faithful.", "SRC", "REF", "CAND")
    assert JUDGE_MARKER in msgs[0]["content"] and "Be faithful." in msgs[0]["content"]
    assert '{"score"' in msgs[0]["content"]
    assert msgs[1]["content"] == "### Source\nSRC\n\n### Reference\nREF\n\n### Candidate\nCAND\n"


def test_parse_judge_variants():
    assert parse_judge('{"score": 4, "reason": "good"}') == (4, "good")
    assert parse_judge('Sure.\n```json\n{"score": 9, "reason": "x"}\n```')[0] == 5      # clamped
    assert parse_judge("score: 3")[0] == 3
    assert parse_judge("no idea")[0] is None
