"""Cloud LLM simulator (OpenAI-compatible) with switchable synthetic failures.

POST /v1/chat/completions  — behaves according to the current mode
GET  /v1/models
GET  /admin/mode           — current mode and counters
POST /admin/mode           — {"mode": "ok|429|quota|503|timeout|garbage|401", "retry_after": 10, "delay": 12}
GET  /admin/last           — last request body received (synthetic data only, no real token needed)
"""
import asyncio
import re
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel

MODES = {"ok", "429", "quota", "503", "timeout", "garbage", "401"}
state = {"mode": "ok", "retry_after": 10, "delay": 12.0, "calls": {}, "last": None, "changed_at": time.time()}
app = FastAPI(title="cloud-mock")


class ModeIn(BaseModel):
    mode: str
    retry_after: int | None = None
    delay: float | None = None


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/admin/mode")
def get_mode():
    return {k: v for k, v in state.items() if k != "last"}


@app.post("/admin/mode")
def set_mode(m: ModeIn):
    if m.mode not in MODES:
        return JSONResponse({"error": f"mode must be one of {sorted(MODES)}"}, status_code=400)
    state["mode"], state["changed_at"] = m.mode, time.time()
    if m.retry_after is not None:
        state["retry_after"] = m.retry_after
    if m.delay is not None:
        state["delay"] = m.delay
    return get_mode()


@app.get("/admin/last")
def last():
    return state["last"] or {}


@app.get("/v1/models")
def models():
    return {"object": "list", "data": [{"id": "mock", "object": "model"}]}


def synthetic_answer(messages: list[dict]) -> str:
    """Answer built from passage [1]: first sentence + citation, like a well-behaved model."""
    user = next((m["content"] for m in reversed(messages) if m.get("role") == "user"), "")
    m = re.search(r"^\[1\][^\n]*\n(.+?)(?:\n\n|\Z)", user, re.S | re.M)
    if not m:
        return "В базе нет сведений об этом."
    first = re.split(r"(?<=[.!?])\s", m.group(1).strip())[0]
    return f"{first} [1] (ответ имитатора облака)"


@app.post("/v1/chat/completions")
async def chat(request: Request):
    body = await request.json()
    state["last"] = {"received_at": time.time(), "mode": state["mode"],
                     "authorization_present": bool(request.headers.get("authorization")), "body": body}
    mode = state["mode"]
    state["calls"][mode] = state["calls"].get(mode, 0) + 1
    if mode == "429":
        return JSONResponse({"error": {"type": "rate_limit_exceeded", "message": "Too many requests"}},
                            status_code=429, headers={"Retry-After": str(state["retry_after"])})
    if mode == "quota":
        return JSONResponse({"error": {"type": "insufficient_quota", "code": "insufficient_quota",
                                       "message": "You exceeded your current quota (free tier tokens)"}},
                            status_code=429, headers={"Retry-After": str(state["retry_after"])})
    if mode == "503":
        return JSONResponse({"error": {"message": "upstream unavailable"}}, status_code=503)
    if mode == "401":
        return JSONResponse({"error": {"type": "invalid_api_key", "message": "Invalid API key"}}, status_code=401)
    if mode == "garbage":
        return PlainTextResponse("<html>gateway error</html>", status_code=200)
    if mode == "timeout":
        await asyncio.sleep(state["delay"])
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:10]}", "object": "chat.completion", "created": int(time.time()),
        "model": body.get("model", "mock"),
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": synthetic_answer(body.get("messages", []))}}],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }
