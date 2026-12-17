"""Mock OpenAI-compatible LLM server for Gatekeeper development and eval CI.

It is NOT an intelligent model. It is a small deterministic rule-based simulator whose
output depends on the *prompt text*, which is what lets the eval gate demonstrate
"a bad prompt change is caught before merge" with no GPU, no cloud account and no cost:

  * classifier prompts  -> JSON {"category", "urgency"} chosen by keyword rules.
    Drop the "JSON" instruction from the prompt and it answers in prose (regression).
    Drop the label "feature_request" and it emits "feature" instead (label drift).
  * summarizer prompts  -> first two sentences if the prompt says "at most two
    sentences", otherwise the whole article; "creative"/"embellish" prompts make it
    append an invented sentence (hallucination).
  * judge prompts       -> (marker [[GATEKEEPER_JUDGE]]) scores 1-5 by how much of the
    candidate is unsupported by the source text.

Fault injection for failover drills:  POST /admin/mode {"mode": "down"|"error"|"hang"|"slow"|"ok", "delay_ms": 0}
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

NAME = os.getenv("MOCK_NAME", "mock")
BASE_LATENCY_MS = float(os.getenv("MOCK_LATENCY_MS", "30"))
CHUNK_DELAY_MS = float(os.getenv("MOCK_CHUNK_DELAY_MS", "8"))

state: dict = {"mode": "ok", "delay_ms": 0.0}
app = FastAPI(title="Gatekeeper mock LLM")

# --------------------------------------------------------------------------- rules

CATEGORY_ORDER = ["billing", "bug", "account", "feature_request"]
CATEGORY_KEYWORDS = {
    "billing": ["invoice", "charged", "charge ", "refund", "payment", "billing", "receipt", "subscription"],
    "bug": ["error", "crash", "broken", "bug", "exception", "fails", "failing", "not working", "stack trace"],
    "account": ["password", "login", "log in", "username", "two-factor", "2fa", "locked out", "email address"],
    "feature_request": ["feature", "would be nice", "please add", "wish", "support for", "could you add", "dark mode"],
}
HIGH_WORDS = ["outage", "is down", "down for", "immediately", "urgent", "asap", "production", "cannot access", "locked out"]
LOW_WORDS = ["no rush", "whenever", "when you get a chance", "would be nice", "someday", "suggestion"]

SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
HALLUCINATION = "Insiders also predict the firm will relocate its headquarters overseas soon."


def classify(ticket: str) -> tuple[str, str]:
    text = ticket.lower()
    best, best_hits = CATEGORY_ORDER[0], -1
    for cat in CATEGORY_ORDER:
        hits = sum(1 for kw in CATEGORY_KEYWORDS[cat] if kw in text)
        if hits > best_hits:
            best, best_hits = cat, hits
    if any(w in text for w in HIGH_WORDS):
        urgency = "high"
    elif any(w in text for w in LOW_WORDS):
        urgency = "low"
    else:
        urgency = "medium"
    return best, urgency


def respond_classifier(system: str, user: str) -> str:
    category, urgency = classify(user)
    sys_l = system.lower()
    if category == "feature_request" and "feature_request" not in sys_l:
        category = "feature"  # label drift when the prompt no longer names the label
    if "json" not in sys_l:
        return f"This looks like a {category.replace('_', ' ')} ticket with {urgency} urgency."
    payload = {"category": category}
    if "urgency" in sys_l:
        payload["urgency"] = urgency
    return json.dumps(payload)


def respond_summarizer(system: str, user: str) -> str:
    text = re.sub(r"^\s*article:\s*", "", user.strip(), flags=re.IGNORECASE)
    sentences = [s for s in SENTENCE_SPLIT.split(text) if s]
    sys_l = system.lower()
    out = " ".join(sentences[:2]) if "at most two sentences" in sys_l else " ".join(sentences)
    if any(w in sys_l for w in ("creative", "embellish", "engaging")):
        out = f"{out} {HALLUCINATION}"
    return out


JUDGE_RE = re.compile(r"### Source\n(.*?)\n\n### Reference\n(.*?)\n\n### Candidate\n(.*)\Z", re.DOTALL)


def respond_judge(user: str) -> str:
    m = JUDGE_RE.search(user)
    if not m:
        return json.dumps({"score": 3, "reason": "mock judge could not parse the request"})
    source, reference, candidate = m.group(1), m.group(2), m.group(3)
    words = lambda s: re.findall(r"[a-z]{4,}", s.lower())
    support = set(words(source)) | set(words(reference))
    cand = words(candidate)
    unsupported = [w for w in cand if w not in support]
    ratio = len(unsupported) / max(1, len(cand))
    score = max(1, min(5, round(5 - 12 * ratio)))
    reason = "all content supported by the source" if not unsupported else f"unsupported terms: {', '.join(sorted(set(unsupported))[:6])}"
    return json.dumps({"score": score, "reason": reason})


def generate(messages: list[dict]) -> str:
    system = "\n".join(str(m.get("content", "")) for m in messages if m.get("role") == "system")
    users = [str(m.get("content", "")) for m in messages if m.get("role") == "user"]
    user = users[-1] if users else ""
    sys_l = system.lower()
    if "[[gatekeeper_judge]]" in sys_l:
        return respond_judge(user)
    if "support-ticket classifier" in sys_l or "classif" in sys_l:
        return respond_classifier(system, user)
    if "summar" in sys_l:
        return respond_summarizer(system, user)
    return f"[{NAME}] " + (user[:200] if user else "Hello from the mock model.")


# --------------------------------------------------------------------------- server

def _count_tokens(text: str) -> int:
    return max(1, int(len(text.split()) * 1.3))


async def _fault() -> JSONResponse | None:
    mode = state["mode"]
    if mode == "down":
        return JSONResponse({"error": {"message": "mock backend is down", "type": "unavailable"}}, status_code=503)
    if mode == "error":
        return JSONResponse({"error": {"message": "mock internal error", "type": "server_error"}}, status_code=500)
    if mode == "hang":
        await asyncio.sleep(120)
    if mode == "slow":
        await asyncio.sleep(state["delay_ms"] / 1000)
    return None


@app.get("/healthz")
async def healthz():
    return {"ok": True, "name": NAME, "mode": state["mode"]}


@app.get("/admin/mode")
async def get_mode():
    return state


@app.post("/admin/mode")
async def set_mode(request: Request):
    body = await request.json()
    mode = body.get("mode", "ok")
    if mode not in {"ok", "down", "error", "hang", "slow"}:
        return JSONResponse({"error": "mode must be ok|down|error|hang|slow"}, status_code=400)
    state["mode"] = mode
    state["delay_ms"] = float(body.get("delay_ms", 0))
    return state


@app.get("/v1/models")
async def models():
    return {"object": "list", "data": [{"id": NAME, "object": "model"}]}


@app.post("/v1/chat/completions")
async def chat(request: Request):
    body = await request.json()
    fault = await _fault()
    if fault is not None:
        return fault

    messages = body.get("messages", [])
    model = body.get("model") or NAME
    await asyncio.sleep(BASE_LATENCY_MS / 1000)
    content = generate(messages)
    prompt_tokens = sum(_count_tokens(str(m.get("content", ""))) for m in messages)
    completion_tokens = _count_tokens(content)
    cid = f"chatcmpl-{uuid.uuid4().hex[:16]}"
    created = int(time.time())

    if not body.get("stream"):
        return {
            "id": cid, "object": "chat.completion", "created": created, "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                      "total_tokens": prompt_tokens + completion_tokens},
        }

    include_usage = bool((body.get("stream_options") or {}).get("include_usage"))

    async def sse():
        def chunk(delta, finish=None, usage=None):
            obj = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
                   "choices": [{"index": 0, "delta": delta, "finish_reason": finish}] if usage is None else []}
            if usage is not None:
                obj["usage"] = usage
            return f"data: {json.dumps(obj)}\n\n"

        yield chunk({"role": "assistant", "content": ""})
        words = re.findall(r"\S+\s*", content)
        for i in range(0, len(words), 2):
            await asyncio.sleep(CHUNK_DELAY_MS / 1000)
            yield chunk({"content": "".join(words[i:i + 2])})
        yield chunk({}, finish="stop")
        if include_usage:
            yield chunk({}, usage={"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                                   "total_tokens": prompt_tokens + completion_tokens})
        yield "data: [DONE]\n\n"

    return StreamingResponse(sse(), media_type="text/event-stream")
