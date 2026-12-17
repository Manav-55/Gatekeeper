"""Semantic-cache benchmark: hit rate and cost reduction on a synthetic, *disclosed* workload.

    python scripts/cache_benchmark.py --requests 300

The numbers depend entirely on the traffic mix, so the mix is explicit and printed with the result.
Use --replay with a file of sanitized prompts (one per line) to test a specific workload.

Request classes (each repeat of a base prompt is transformed one of these ways):
  exact       identical text
  case_punct  different casing / punctuation / spacing
  near_dup    long templated prompt where one token (an order number) changed
  paraphrase  same meaning, different words (needs a real embedding model; the built-in hasher mostly misses)
  unique      a brand new question
"""
from __future__ import annotations

import argparse
import json
import random
import time
from collections import defaultdict

import httpx
from _common import GATEWAY, OUT_DIR, bearer, load_keys

QUESTIONS = [
    "What is your refund policy for annual plans?",
    "How do I reset my password if I no longer have access to my email?",
    "Which payment methods do you accept for enterprise accounts?",
    "Can I export all of my data to CSV before cancelling?",
    "How long do you keep deleted projects in the recycle bin?",
    "Do you offer a discount for non-profit organisations?",
    "What happens to my API keys when I downgrade my plan?",
    "Is there an SLA for the premium support tier?",
    "How do I add a new teammate and limit what they can see?",
    "Where can I download last year's invoices?",
]
PARAPHRASES = {
    "What is your refund policy for annual plans?": "If I pay yearly, can I get my money back?",
    "How do I reset my password if I no longer have access to my email?": "I lost my email account, how can I recover my login?",
    "Can I export all of my data to CSV before cancelling?": "Before I close my account am I able to download everything as a spreadsheet?",
}
TEMPLATE = ("You are a support assistant for Acme. Customer {name} (order #{order}) writes: \"{q}\" "
            "Answer politely using the published policy, in at most three sentences, and mention the order number.")
NAMES = ["Ada", "Grace", "Linus", "Margaret", "Dennis", "Barbara"]
WORDS = ["glacier", "ledger", "orchard", "turbine", "harbor", "compiler", "lantern", "quartz", "meadow", "circuit", "velvet", "anchor", "saffron", "beacon", "pillar", "ferment", "cobalt", "mosaic", "thunder", "marble", "copper", "summit", "canyon", "pigment", "tundra", "rhythm", "vessel", "zenith", "prairie", "lattice", "ember", "cipher", "fjord", "bamboo", "magnet", "nebula", "quiver", "walnut", "falcon", "granite", "harvest", "island", "jasmine", "kernel", "lagoon", "monsoon", "nectar", "oyster", "pebble", "quarry", "ribbon", "sapphire", "thistle", "umbra", "vortex", "willow", "yonder", "zephyr"]


def build_workload(n: int, rng: random.Random, mix: dict[str, float]) -> list[tuple[str, str]]:
    classes, weights = list(mix), list(mix.values())
    out: list[tuple[str, str]] = []
    for i in range(n):
        cls = rng.choices(classes, weights)[0]
        base = rng.choice(QUESTIONS)
        if cls == "exact":
            out.append((cls, base))
        elif cls == "case_punct":
            variants = [base.lower(), base.upper(), base.rstrip("?") + " ??", "  " + base + "  ", base.replace(" ", "  ")]
            out.append((cls, rng.choice(variants)))
        elif cls == "near_dup":
            out.append((cls, TEMPLATE.format(name=rng.choice(NAMES), order=rng.randint(10000, 99999), q=base)))
        elif cls == "paraphrase":
            out.append((cls, PARAPHRASES.get(base, "Quick question: " + base.lower().replace("your", "the"))))
        else:
            words = rng.sample(WORDS, 9)
            prompt = (
                f"Explain how {words[0]} relates to {words[1]} when {words[2]}, {words[3]} and {words[4]} "
                f"are involved, with an example about {words[5]} and {words[6]} ({words[7]} {words[8]} #{i})"
            )
            out.append(("unique", prompt))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--requests", type=int, default=300)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--tenant", default="bench")
    ap.add_argument("--model", default="qwen-local")
    ap.add_argument("--replay", help="file with one real prompt per line (overrides the synthetic mix)")
    ap.add_argument("--mix", default="exact=0.30,case_punct=0.15,near_dup=0.25,paraphrase=0.10,unique=0.20")
    args = ap.parse_args()

    rng = random.Random(args.seed)
    if args.replay:
        with open(args.replay, encoding="utf-8") as prompts:
            workload = [("replay", ln.strip()) for ln in prompts if ln.strip()]
    else:
        mix = {k: float(v) for k, v in (p.split("=") for p in args.mix.split(","))}
        workload = build_workload(args.requests, rng, mix)
        # warm the cache with each base prompt + the template so repeats have something to hit
        warm = [("warmup", q) for q in QUESTIONS] + [("warmup", TEMPLATE.format(name="Ada", order=11111, q=q)) for q in QUESTIONS]
        workload = warm + workload

    key = load_keys()[args.tenant]
    per_class = defaultdict(lambda: {"n": 0, "hits": 0})
    cost = saved = 0.0
    latencies_hit: list[float] = []
    latencies_miss: list[float] = []
    with httpx.Client(base_url=GATEWAY, timeout=60) as http:
        for cls, text in workload:
            body = {"model": args.model, "temperature": 0, "messages": [{"role": "user", "content": text}]}
            t = time.perf_counter()
            r = http.post("/v1/chat/completions", json=body, headers=bearer(key))
            ms = (time.perf_counter() - t) * 1000
            if r.status_code != 200:
                print("error", r.status_code, r.text[:120])
                continue
            hit = r.headers.get("x-gatekeeper-cache") == "hit"
            cost += float(r.headers.get("x-gatekeeper-cost-usd", 0))
            saved += float(r.headers.get("x-gatekeeper-saved-usd", 0))
            if cls != "warmup":
                per_class[cls]["n"] += 1
                per_class[cls]["hits"] += hit
                (latencies_hit if hit else latencies_miss).append(ms)
            time.sleep(0.12 if cls == "warmup" else 0.02)   # let background cache writes land

    measured = {k: v for k, v in per_class.items()}
    total = sum(v["n"] for v in measured.values())
    hits = sum(v["hits"] for v in measured.values())
    print(f"\nworkload: {args.mix if not args.replay else 'replay'}   requests measured: {total}")
    print(f"{'class':<12}{'requests':>9}{'hits':>6}{'hit rate':>10}")
    for cls, v in sorted(measured.items()):
        print(f"{cls:<12}{v['n']:>9}{v['hits']:>6}{v['hits'] / max(1, v['n']):>10.0%}")
    reduction = saved / (cost + saved) * 100 if (cost + saved) else 0.0
    print(f"\noverall hit rate        {hits / max(1, total):.1%}")
    print(f"spend with cache        ${cost:.6f}")
    print(f"spend without cache     ${cost + saved:.6f}   (spend + savings)")
    print(f"cost reduction          {reduction:.1f}%")
    if latencies_hit and latencies_miss:
        med = lambda xs: sorted(xs)[len(xs) // 2]
        print(f"median latency          hit {med(latencies_hit):.0f} ms   miss {med(latencies_miss):.0f} ms")
    OUT_DIR.mkdir(exist_ok=True)
    (OUT_DIR / "cache-benchmark.json").write_text(json.dumps(
        {"mix": args.mix, "per_class": measured, "hit_rate": hits / max(1, total), "cost": cost, "saved": saved,
         "cost_reduction_pct": reduction}, indent=2))
    print("\nsaved -> scripts/out/cache-benchmark.json")


if __name__ == "__main__":
    main()
