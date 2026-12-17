"""Shared helpers for the demo / benchmark scripts."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
# Use a different file per environment (e.g. GK_KEYS_FILE=.aws-keys.json) so local and deployed keys never mix.
KEYS_FILE = Path(os.getenv("GK_KEYS_FILE") or ROOT / ".demo-keys.json")
OUT_DIR = Path(__file__).resolve().parent / "out"

GATEWAY = os.getenv("GATEWAY_URL", "http://localhost:8080")
MOCK_A = os.getenv("MOCK_A_URL", "http://localhost:9001")


def load_dotenv() -> None:
    """Minimal .env reader so scripts pick up GK_ADMIN_TOKEN without exporting it."""
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def admin_token() -> str:
    load_dotenv()
    token = os.getenv("GK_ADMIN_TOKEN", "")
    if not token or token == "change-me":
        sys.exit("GK_ADMIN_TOKEN is not set (put it in .env or export it)")
    return token


def admin_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {admin_token()}"}


def load_keys() -> dict[str, str]:
    if not KEYS_FILE.exists():
        sys.exit(f"{KEYS_FILE.name} not found - run `python scripts/bootstrap_demo.py` first")
    return json.loads(KEYS_FILE.read_text(encoding="utf-8"))


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    k = (len(ordered) - 1) * pct / 100
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def chat_body(content: str, model: str = "auto", temperature: float | None = 0.0, **extra) -> dict:
    body: dict = {"model": model, "messages": [{"role": "user", "content": content}], **extra}
    if temperature is not None:
        body["temperature"] = temperature
    return body


def client(timeout: float = 60.0) -> httpx.Client:
    return httpx.Client(base_url=GATEWAY, timeout=timeout)
