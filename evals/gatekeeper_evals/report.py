from __future__ import annotations

import json
import os
from pathlib import Path


def _cell(text: str, limit: int = 90) -> str:
    text = " ".join(str(text).split())
    text = (text[: limit - 1] + "…") if len(text) > limit else text
    return text.replace("|", "\\|").replace("`", "'")


def to_markdown(reports: list[dict]) -> str:
    all_ok = all(r["gate"]["passed"] for r in reports)
    lines = [f"## {'✅' if all_ok else '❌'} Prompt eval gate: {'passed' if all_ok else 'FAILED'}", ""]
    lines += ["| Suite | Model | Cases | Pass rate | Judge avg | Regressions | Verdict |", "|---|---|---|---|---|---|---|"]
    for r in reports:
        judge = f"{r['judge_avg']:.2f}" if r["judge_avg"] is not None else "n/a"
        lines.append(
            f"| `{r['suite']}` | {r['model']} | {r['passed']}/{r['n']} | {r['pass_rate']:.0%} | {judge} | "
            f"{len(r['gate']['regressions'])} | {'✅ pass' if r['gate']['passed'] else '❌ blocked'} |"
        )
    for r in reports:
        if r["gate"]["passed"]:
            continue
        lines += ["", f"### ❌ `{r['suite']}` (prompt hash `{r['prompt_hash']}`)", ""]
        lines += [f"- {reason}" for reason in r["gate"]["reasons"]]
        failing = [c for c in r["cases"] if not c["passed"]][:10]
        if failing:
            lines += ["", "| Case | Why it failed | Model output |", "|---|---|---|"]
            for c in failing:
                if c["error"]:
                    why = f"error: {c['error']}"
                else:
                    bad = [f"{name} ({v['detail']})" for name, v in c["checks"].items() if not v["ok"]]
                    if c["judge"] and (c["judge"]["score"] is None or c["judge"]["score"] < 4):
                        bad.append(f"judge {c['judge']['score']}: {c['judge']['reason']}")
                    why = "; ".join(bad)
                lines.append(f"| `{c['id']}` | {_cell(why, 140)} | {_cell(c['output'])} |")
    return "\n".join(lines) + "\n"


def write_outputs(reports: list[dict], report_dir: Path) -> Path:
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "report.json").write_text(json.dumps(reports, indent=2, ensure_ascii=False), encoding="utf-8")
    md = to_markdown(reports)
    (report_dir / "report.md").write_text(md, encoding="utf-8")
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(md)
    return report_dir / "report.md"
