"""Deterministic checks. Each takes (output, case, spec) and returns (ok, detail).

They are the cheap, exact half of the gate; the LLM judge covers what rules cannot.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


def get_path(obj: Any, dotted: str) -> Any:
    for part in dotted.split("."):
        if isinstance(obj, dict) and part in obj:
            obj = obj[part]
        else:
            return None
    return obj


def parse_json(output: str) -> Any:
    """Parse the answer as JSON, tolerating a surrounding ```json fence but nothing else."""
    text = output.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S)
    if fence:
        text = fence.group(1)
    try:
        return json.loads(text)
    except ValueError:
        return None


def _values(spec: dict, case: dict) -> list[str]:
    if "values_from" in spec:
        found = get_path(case, spec["values_from"])
        return [str(v) for v in found] if isinstance(found, list) else []
    return [str(v) for v in spec.get("values", [])]


def json_valid(output, case, spec):
    parsed = parse_json(output)
    return parsed is not None and isinstance(parsed, dict), "output is not a JSON object"


def json_field_in(output, case, spec):
    parsed = parse_json(output)
    value = get_path(parsed, spec["field"]) if parsed is not None else None
    allowed = _values(spec, case)
    return value in allowed, f"{spec['field']}={value!r} not in {allowed}"


def json_field_equals(output, case, spec):
    parsed = parse_json(output)
    value = get_path(parsed, spec["field"]) if parsed is not None else None
    expected = get_path(case, spec["expected_from"]) if "expected_from" in spec else spec.get("value")
    return value == expected, f"{spec['field']}={value!r}, expected {expected!r}"


def regex_match(output, case, spec):
    return re.search(spec["pattern"], output, re.I | re.S) is not None, f"does not match /{spec['pattern']}/"


def regex_not_match(output, case, spec):
    return re.search(spec["pattern"], output, re.I | re.S) is None, f"matches forbidden /{spec['pattern']}/"


def contains_all(output, case, spec):
    missing = [v for v in _values(spec, case) if v.lower() not in output.lower()]
    return not missing, f"missing: {missing}"


def contains_any(output, case, spec):
    vals = _values(spec, case)
    return any(v.lower() in output.lower() for v in vals), f"none of {vals} present"


def not_contains_any(output, case, spec):
    hits = [v for v in _values(spec, case) if v.lower() in output.lower()]
    return not hits, f"forbidden content present: {hits}"


def max_chars(output, case, spec):
    return len(output) <= spec["value"], f"{len(output)} chars > {spec['value']}"


def min_chars(output, case, spec):
    return len(output) >= spec["value"], f"{len(output)} chars < {spec['value']}"


def max_sentences(output, case, spec):
    n = len([s for s in SENTENCE_SPLIT.split(output.strip()) if s])
    return n <= spec["value"], f"{n} sentences > {spec['value']}"


def equals_expected(output, case, spec):
    expected = get_path(case, spec.get("expected_from", "expected.answer"))
    ok = output.strip().lower() == str(expected).strip().lower()
    return ok, f"got {output.strip()[:60]!r}, expected {expected!r}"


CHECKS: dict[str, Callable[[str, dict, dict], tuple[bool, str]]] = {
    "json_valid": json_valid,
    "json_field_in": json_field_in,
    "json_field_equals": json_field_equals,
    "regex_match": regex_match,
    "regex_not_match": regex_not_match,
    "contains_all": contains_all,
    "contains_any": contains_any,
    "not_contains_any": not_contains_any,
    "max_chars": max_chars,
    "min_chars": min_chars,
    "max_sentences": max_sentences,
    "equals_expected": equals_expected,
}


def check_name(spec: dict) -> str:
    if spec.get("name"):
        return spec["name"]
    return spec["type"] + (f":{spec['field']}" if "field" in spec else "")


def run_check(spec: dict, output: str, case: dict) -> tuple[bool, str]:
    fn = CHECKS.get(spec["type"])
    if fn is None:
        raise ValueError(f"unknown check type '{spec['type']}'. Known: {', '.join(sorted(CHECKS))}")
    ok, detail = fn(output, case, spec)
    return bool(ok), "" if ok else detail
