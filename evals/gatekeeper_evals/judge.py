"""LLM-as-judge: score a candidate answer 1-5 against a rubric, source text and optional reference."""
from __future__ import annotations

import json
import re

JUDGE_MARKER = "[[GATEKEEPER_JUDGE]]"   # lets the bundled mock backend recognise judge calls

JUDGE_SYSTEM = (
    JUDGE_MARKER + "\n"
    "You are a strict, impartial evaluator of an AI assistant's answer.\n"
    "Rubric:\n{rubric}\n\n"
    "Score the candidate from 1 (unacceptable) to 5 (excellent). Penalise any claim that the Source does not support. "
    'Respond ONLY with JSON: {"score": <integer 1-5>, "reason": "<one short sentence>"}'
)


def build_judge_messages(rubric: str, source: str, reference: str, candidate: str) -> list[dict]:
    system = JUDGE_SYSTEM.replace("{rubric}", rubric.strip())
    user = f"### Source\n{source}\n\n### Reference\n{reference}\n\n### Candidate\n{candidate}\n"
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def parse_judge(text: str) -> tuple[int | None, str]:
    match = re.search(r"\{.*\}", text, re.S)
    if match:
        try:
            obj = json.loads(match.group(0))
            score = int(round(float(obj["score"])))
            return max(1, min(5, score)), str(obj.get("reason", ""))[:300]
        except (ValueError, KeyError, TypeError):
            pass
    loose = re.search(r'"?score"?\s*[:=]\s*([1-5])', text)
    if loose:
        return int(loose.group(1)), "score parsed loosely from judge output"
    return None, f"unparseable judge output: {text[:120]!r}"
