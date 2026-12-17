"""Loading eval suites from disk.

A suite is one directory:
    prompt.yaml    the prompt under test (name, tenant, model, params, system, user)
    golden.jsonl   one JSON object per line: {"id", "input", "expected": {...}, "vars": {...}}
    suite.yaml     deterministic checks, optional LLM-judge settings, and gate thresholds
    baseline.json  scores of the last accepted prompt (written by `gatekeeper-evals baseline`)
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


def render(template: str, variables: dict[str, str]) -> str:
    def repl(m: re.Match) -> str:
        name = m.group(1)
        if name not in variables:
            raise KeyError(f"template variable '{name}' is not provided by the golden case")
        return str(variables[name])

    return PLACEHOLDER.sub(repl, template)


@dataclass
class Suite:
    name: str
    path: Path
    prompt: dict
    cases: list[dict]
    config: dict
    baseline: dict | None = None
    errors: list[str] = field(default_factory=list)

    @property
    def prompt_hash(self) -> str:
        blob = json.dumps(
            {k: self.prompt.get(k) for k in ("system", "user", "params")}, sort_keys=True, ensure_ascii=False
        )
        return hashlib.sha256(blob.encode()).hexdigest()[:12]


def load_suite(path: Path, prompt_file: Path | None = None) -> Suite:
    prompt = yaml.safe_load((prompt_file or path / "prompt.yaml").read_text(encoding="utf-8"))
    for key in ("name", "user"):
        if not prompt.get(key):
            raise ValueError(f"{path}: prompt is missing '{key}'")
    config = yaml.safe_load((path / "suite.yaml").read_text(encoding="utf-8")) or {}

    cases: list[dict] = []
    for lineno, line in enumerate((path / "golden.jsonl").read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path / 'golden.jsonl'}:{lineno}: invalid JSON ({exc})") from exc
        if "id" not in case or "input" not in case:
            raise ValueError(f"{path / 'golden.jsonl'}:{lineno}: each case needs 'id' and 'input'")
        cases.append(case)
    if not cases:
        raise ValueError(f"{path}: golden.jsonl has no cases")
    ids = [c["id"] for c in cases]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{path}: duplicate case ids in golden.jsonl")

    baseline_path = path / "baseline.json"
    baseline = json.loads(baseline_path.read_text(encoding="utf-8")) if baseline_path.exists() else None
    return Suite(name=path.name, path=path, prompt=prompt, cases=cases, config=config, baseline=baseline)


def discover(root: Path, only: list[str] | None = None) -> list[Path]:
    dirs = sorted(p for p in root.iterdir() if p.is_dir() and (p / "prompt.yaml").exists())
    if only:
        missing = set(only) - {p.name for p in dirs}
        if missing:
            raise ValueError(f"unknown suite(s): {', '.join(sorted(missing))}; available: {', '.join(p.name for p in dirs)}")
        dirs = [p for p in dirs if p.name in only]
    return dirs
