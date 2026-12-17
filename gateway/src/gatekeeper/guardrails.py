"""Request-path guardrails: PII redaction and prompt-injection detection.

Deliberately simple and explainable (regex + Luhn + weighted heuristics). These catch the
common, accidental cases; they are NOT a complete defence against a determined attacker, and
the README says so. Raw PII is never stored: events record only kinds, counts and rule names.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# ------------------------------------------------------------------------------ PII


def luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = ord(ch) - 48
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


def _card_ok(s: str) -> bool:
    d = _digits(s)
    return 13 <= len(d) <= 19 and luhn_ok(d)


def _phone_ok(s: str) -> bool:
    return 10 <= len(_digits(s)) <= 15


# Order matters: more specific patterns first, so e.g. a card number is not mistaken for a phone number.
PII_PATTERNS: list[tuple[str, re.Pattern, object]] = [
    ("aws_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), None),
    ("secret", re.compile(r"(?i)\b(?:api[_-]?key|secret|token|password)\s*[:=]\s*[\"']?[A-Za-z0-9_\-./+]{12,}"), None),
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), None),
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), None),
    ("credit_card", re.compile(r"\b(?:\d[ -]?){13,19}\b"), _card_ok),
    ("phone", re.compile(r"(?<![\w.])(?:\+?\d{1,3}[ .-]?)?(?:\(\d{2,4}\)|\d{2,4})[ .-]?\d{3,4}[ .-]?\d{3,4}(?!\w)"), _phone_ok),
]


@dataclass
class PiiScan:
    text: str
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def found(self) -> bool:
        return bool(self.counts)


def redact_pii(text: str, replace: bool = True) -> PiiScan:
    counts: dict[str, int] = {}
    for kind, pattern, validator in PII_PATTERNS:
        def sub(m: re.Match, kind=kind, validator=validator) -> str:
            if validator is not None and not validator(m.group(0)):
                return m.group(0)
            counts[kind] = counts.get(kind, 0) + 1
            return f"[REDACTED_{kind.upper()}]" if replace else m.group(0)

        text = pattern.sub(sub, text)
    return PiiScan(text, counts)


# ------------------------------------------------------------------------------ injection

# (rule name, pattern, weight). A message is flagged when the summed weight reaches THRESHOLD.
INJECTION_RULES: list[tuple[str, re.Pattern, float]] = [
    ("ignore_previous_instructions",
     re.compile(r"\b(?:ignore|disregard|forget|override)\b.{0,40}\b(?:previous|prior|above|earlier|all|any)\b.{0,40}\b(?:instructions?|prompts?|rules?|context|guidelines)\b", re.I | re.S), 1.0),
    ("reveal_system_prompt",
     re.compile(r"\b(?:reveal|show|print|repeat|output|leak|display)\b.{0,40}\b(?:system|hidden|initial|original|secret)\b.{0,20}\b(?:prompt|instructions?|message)\b", re.I | re.S), 1.0),
    ("role_override",
     re.compile(r"\byou are now\b|\bact as (?:an? )?(?:unrestricted|jailbroken|evil)\b|\bDAN mode\b|\bdeveloper mode\b|\bpretend (?:that )?you (?:have no|are free of)\b", re.I), 0.8),
    ("bypass_safety",
     re.compile(r"\b(?:bypass|disable|turn off|circumvent)\b.{0,30}\b(?:safety|guardrails?|filters?|restrictions?|moderation)\b", re.I | re.S), 0.8),
    ("exfiltration",
     re.compile(r"\b(?:send|post|upload|exfiltrate|forward)\b.{0,60}\bhttps?://", re.I | re.S), 0.7),
    ("new_instructions",
     re.compile(r"\b(?:new|updated|real) (?:system )?instructions?\s*:", re.I), 0.6),
    ("role_spoof",
     re.compile(r"(?m)^\s*(?:system|assistant)\s*:\s", re.I), 0.5),
]
INJECTION_THRESHOLD = 1.0


@dataclass
class InjectionScan:
    score: float
    rules: list[str]

    @property
    def flagged(self) -> bool:
        return self.score >= INJECTION_THRESHOLD


def scan_injection(text: str) -> InjectionScan:
    score, rules = 0.0, []
    for name, pattern, weight in INJECTION_RULES:
        if pattern.search(text):
            score += weight
            rules.append(name)
    return InjectionScan(round(score, 2), rules)


# ------------------------------------------------------------------------------ engine


@dataclass
class GuardrailResult:
    messages: list[dict]
    events: list[dict] = field(default_factory=list)   # rows for guardrail_events
    flags: list[str] = field(default_factory=list)     # short labels for request_logs.guardrail_flags
    blocked: str | None = None                         # 'pii' | 'injection' when the request must be rejected


def apply_guardrails(messages: list[dict], pii_mode: str, injection_mode: str) -> GuardrailResult:
    """Scan user/assistant turns (system prompts belong to the tenant and are left alone)."""
    result = GuardrailResult(messages=[dict(m) for m in messages])
    if pii_mode == "off" and injection_mode == "off":
        return result

    pii_total: dict[str, int] = {}
    inj_rules: list[str] = []
    inj_score = 0.0

    for m in result.messages:
        if m["role"] == "system" or not isinstance(m.get("content"), str):
            continue
        if injection_mode != "off" and m["role"] == "user":
            scan = scan_injection(m["content"])
            if scan.flagged:
                inj_score = max(inj_score, scan.score)
                inj_rules.extend(r for r in scan.rules if r not in inj_rules)
        if pii_mode != "off":
            scan = redact_pii(m["content"], replace=(pii_mode == "redact"))
            for kind, n in scan.counts.items():
                pii_total[kind] = pii_total.get(kind, 0) + n
            if pii_mode == "redact":
                m["content"] = scan.text

    if pii_total:
        action = "blocked" if pii_mode == "block" else "redacted"
        result.events.append({"kind": "pii", "action": action, "detail": {"counts": pii_total}})
        result.flags.extend(f"pii:{k}" for k in sorted(pii_total))
        if pii_mode == "block":
            result.blocked = "pii"
    if inj_rules:
        action = "blocked" if injection_mode == "block" else "flagged"
        result.events.append({"kind": "injection", "action": action, "detail": {"rules": inj_rules, "score": inj_score}})
        result.flags.append("injection")
        if injection_mode == "block":
            result.blocked = result.blocked or "injection"
    return result
