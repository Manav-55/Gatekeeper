"""Create demo tenants + API keys and publish the eval-suite prompts into the gateway.

    python scripts/bootstrap_demo.py

Safe to re-run: existing tenants are kept (their settings are refreshed); a key is only created
for a tenant when .demo-keys.json has none (plaintext keys cannot be recovered from the gateway).
"""
from __future__ import annotations

import json
import os

import httpx
import yaml
from _common import GATEWAY, KEYS_FILE, ROOT, admin_headers

TENANTS = [
    # slug, settings
    ("acme", {"name": "Acme Corp", "rpm_limit": 600, "monthly_budget_usd": 25.0, "routing_policy": "balanced",
              "pii_mode": "redact", "injection_mode": "flag"}),
    ("globex", {"name": "Globex", "rpm_limit": 120, "monthly_budget_usd": 5.0, "routing_policy": "cost",
                "pii_mode": "redact", "injection_mode": "block"}),
    ("tiny", {"name": "Tiny (rate-limit demo)", "rpm_limit": 5, "monthly_budget_usd": 5.0, "routing_policy": "balanced"}),
    ("broke", {"name": "Broke (budget demo)", "rpm_limit": 60, "monthly_budget_usd": 0.0, "routing_policy": "balanced"}),
    ("bench", {"name": "Benchmarks", "rpm_limit": 100000, "monthly_budget_usd": None, "routing_policy": "balanced",
               "cache_enabled": True, "pii_mode": "off", "injection_mode": "off"}),
]


def main() -> None:
    headers = admin_headers()
    keys: dict[str, str] = json.loads(KEYS_FILE.read_text()) if KEYS_FILE.exists() else {}
    with httpx.Client(base_url=GATEWAY, headers=headers, timeout=30) as http:
        for slug, settings in TENANTS:
            resp = http.post("/admin/tenants", json={"slug": slug, **settings})
            if resp.status_code == 201:
                print(f"created tenant {slug}")
            elif resp.status_code == 409:
                patch = {k: v for k, v in settings.items() if k != "name"}
                http.patch(f"/admin/tenants/{slug}", json=patch).raise_for_status()
                print(f"tenant {slug} exists - settings refreshed")
            else:
                raise SystemExit(f"could not create {slug}: {resp.status_code} {resp.text}")
            if slug not in keys:
                created = http.post(f"/admin/tenants/{slug}/keys", json={"label": "demo"})
                created.raise_for_status()
                keys[slug] = created.json()["key"]
                print(f"  issued key for {slug}")

        KEYS_FILE.write_text(json.dumps(keys, indent=2), encoding="utf-8")
        print(f"keys saved to {KEYS_FILE.name} (git-ignored; treat it like a password file)")

        for suite_dir in sorted((ROOT / "evals" / "suites").iterdir()):
            prompt_file = suite_dir / "prompt.yaml"
            if not prompt_file.exists():
                continue
            p = yaml.safe_load(prompt_file.read_text(encoding="utf-8"))
            # prompt.yaml names a local mock model; on a deployment with a different catalog set PROMPT_MODEL_HINT (e.g. auto)
            body = {"name": p["name"], "system": p.get("system", ""), "user": p["user"], "params": p.get("params") or {},
                    "model_hint": os.getenv("PROMPT_MODEL_HINT") or p.get("model"), "note": "bootstrap_demo", "activate": True}
            out = http.post(f"/admin/tenants/{p['tenant']}/prompts", json=body)
            out.raise_for_status()
            info = out.json()
            print(f"prompt {p['tenant']}/{p['name']} -> v{info['version']} ({'new' if info['created'] else 'unchanged'})")

    print("\nDone. Next: python scripts/smoke_test.py")


if __name__ == "__main__":
    main()
