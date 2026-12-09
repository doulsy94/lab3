"""«Линия» knowledge portal: search, section tree, RAG answers with cloud -> CPU -> search_only routing."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from pathlib import Path
from typing import Optional

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

import rag
from mcp_client import McpToolError, McpUnavailable, call_tool
from router import CloudState, Failure, classify_http

# ------------------------------------------------------------------ config
def env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


CFG = {
    "MCP_URL": env("MCP_URL", "http://kb-mcp:8000/mcp"),
    "MCP_TOKEN": env("MCP_TOKEN"),
    "MCP_TIMEOUT": float(env("MCP_TIMEOUT", "3")),
    "CLOUD_BASE_URL": env("CLOUD_BASE_URL", "https://api.llm7.io/v1").rstrip("/"),
    "CLOUD_MODEL": env("CLOUD_MODEL", "default"),
    "CLOUD_API_KEY": env("LLM7_API_KEY"),
    "CLOUD_TIMEOUT": float(env("CLOUD_TIMEOUT", "8")),
    "CLOUD_MAX_TOKENS": int(env("CLOUD_MAX_TOKENS", "300")),
    "LOCAL_BASE_URL": env("LOCAL_BASE_URL", "http://llm-local:8080").rstrip("/"),
    "LOCAL_MODEL": env("LOCAL_MODEL", "line-local"),
    "LOCAL_API": env("LOCAL_API", "ollama"),            # ollama | openai (llama.cpp server)
    "LOCAL_TIMEOUT": float(env("LOCAL_TIMEOUT", "75")),
    "LOCAL_MAX_TOKENS": int(env("LOCAL_MAX_TOKENS", "160")),
    "LOCAL_NUM_CTX": int(env("LOCAL_NUM_CTX", "2048")),
    "LOCAL_THREADS": int(env("LOCAL_THREADS", "2")),
    "LOCAL_MAX_WAITING": int(env("LOCAL_MAX_WAITING", "1")),
    "TOTAL_TIMEOUT": float(env("TOTAL_TIMEOUT", "88")),
    "CONTEXT_BUDGET": int(env("CONTEXT_BUDGET_TOKENS", "1100")),
    "MAX_PASSAGES": int(env("MAX_PASSAGES", "4")),
    "MIN_TOP_SCORE": float(env("MIN_TOP_SCORE", "4.0")),
    "STRICT_CITATIONS": env("STRICT_CITATIONS", "false").lower() == "true",
    "PAUSES": {
        "rate_limit": float(env("PAUSE_RATE_LIMIT", "60")),
        "quota": float(env("PAUSE_QUOTA", "1800")),
        "error": float(env("PAUSE_ERROR", "30")),
        "config": float(env("PAUSE_CONFIG", "300")),
    },
    "ENVIRONMENT": env("ENVIRONMENT", "local"),
}
STATIC = Path(__file__).with_name("static")

logging.basicConfig(level=env("LOG_LEVEL", "INFO"), format="%(message)s")
log = logging.getLogger("portal")
for noisy in ("httpx", "mcp"):  # keep only the structured lines in the log
    logging.getLogger(noisy).setLevel(logging.WARNING)


def jlog(**fields) -> None:
    """Structured log line. Never contains question texts or tokens."""
    log.info(json.dumps(fields, ensure_ascii=False, default=str))


app = FastAPI(title="Портал знаний «Линия»", version="1.0.0")
cloud = CloudState()
local_slot = asyncio.Semaphore(1)
local_waiting = 0
http = httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(retries=0))  # one attempt, no auto-retry


# ------------------------------------------------------------------ MCP helpers
async def mcp(name: str, **args) -> dict:
    return await call_tool(CFG["MCP_URL"], name, args, CFG["MCP_TOKEN"], CFG["MCP_TIMEOUT"])


def statuses_from(include_archive: bool, include_drafts: bool, explicit: Optional[list[str]] = None) -> list[str]:
    if explicit:
        return explicit
    st = ["Действует"]
    if include_archive:
        st.append("Архив")
    if include_drafts:
        st.append("Черновик")
    return st


# ------------------------------------------------------------------ LLM calls
async def call_cloud(messages: list[dict]) -> tuple[str | None, Failure | None]:
    if not CFG["CLOUD_API_KEY"]:
        return None, Failure("config", CFG["PAUSES"]["config"], None, "LLM7_API_KEY is not set")
    try:
        resp = await http.post(
            f"{CFG['CLOUD_BASE_URL']}/chat/completions",
            headers={"Authorization": f"Bearer {CFG['CLOUD_API_KEY']}"},
            json={"model": CFG["CLOUD_MODEL"], "messages": messages, "stream": False,
                  "max_tokens": CFG["CLOUD_MAX_TOKENS"], "temperature": 0.2},
            timeout=httpx.Timeout(CFG["CLOUD_TIMEOUT"]),
        )
    except httpx.TimeoutException:
        return None, Failure("timeout", CFG["PAUSES"]["error"], None, f"no answer in {CFG['CLOUD_TIMEOUT']}s")
    except httpx.HTTPError as exc:
        return None, Failure("network", CFG["PAUSES"]["error"], None, type(exc).__name__)
    try:
        body = resp.json()
    except ValueError:
        body = resp.text[:300]
    if resp.status_code != 200:
        return None, classify_http(resp.status_code, {k.lower(): v for k, v in resp.headers.items()}, body, CFG["PAUSES"])
    try:
        text = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return None, Failure("bad_response", CFG["PAUSES"]["error"], 200, "malformed completion")
    return rag.clean_answer(text), None


async def call_local(messages: list[dict], deadline: float) -> tuple[str | None, str]:
    """CPU model. One generation slot + LOCAL_MAX_WAITING waiting places."""
    global local_waiting
    if local_slot.locked() and local_waiting >= CFG["LOCAL_MAX_WAITING"]:
        return None, "local_queue_full"
    local_waiting += 1
    try:
        budget = min(CFG["LOCAL_TIMEOUT"], deadline - time.monotonic())
        if budget <= 1:
            return None, "local_no_time_left"
        try:
            await asyncio.wait_for(local_slot.acquire(), timeout=budget)
        except asyncio.TimeoutError:
            return None, "local_queue_timeout"
    finally:
        local_waiting -= 1
    try:
        budget = min(CFG["LOCAL_TIMEOUT"], deadline - time.monotonic())
        if CFG["LOCAL_API"] == "ollama":
            url, payload = f"{CFG['LOCAL_BASE_URL']}/api/chat", {
                "model": CFG["LOCAL_MODEL"], "messages": messages, "stream": False, "keep_alive": -1,
                "options": {"num_ctx": CFG["LOCAL_NUM_CTX"], "num_predict": CFG["LOCAL_MAX_TOKENS"],
                            "temperature": 0.1, "repeat_penalty": 1.15, "num_thread": CFG["LOCAL_THREADS"]},
            }
        else:
            url, payload = f"{CFG['LOCAL_BASE_URL']}/v1/chat/completions", {
                "model": CFG["LOCAL_MODEL"], "messages": messages, "stream": False,
                "max_tokens": CFG["LOCAL_MAX_TOKENS"], "temperature": 0.2,
            }
        try:
            resp = await http.post(url, json=payload, timeout=httpx.Timeout(max(1.0, budget)))
        except httpx.TimeoutException:
            return None, "local_timeout"
        except httpx.HTTPError as exc:
            return None, f"local_unreachable:{type(exc).__name__}"
        if resp.status_code != 200:
            return None, f"local_http_{resp.status_code}"
        try:
            data = resp.json()
            text = data["message"]["content"] if CFG["LOCAL_API"] == "ollama" else data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            return None, "local_bad_response"
        return rag.clean_answer(text), "ok"
    finally:
        local_slot.release()


# ------------------------------------------------------------------ API models
class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    path: Optional[str] = Field(default=None, max_length=200)
    include_archive: bool = False
    include_drafts: bool = False
    statuses: Optional[list[str]] = None
    version: Optional[str] = Field(default=None, max_length=10)
    private: bool = Field(default=False, description="Приватный режим: облако не используется")


# ------------------------------------------------------------------ routes
@app.middleware("http")
async def request_id_mw(request: Request, call_next):
    rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    request.state.request_id = rid
    started = time.perf_counter()
    response = await call_next(request)
    response.headers["x-request-id"] = rid
    if request.url.path.startswith("/api/") and request.url.path != "/api/ask":
        # path only, query string (search text) is not logged
        jlog(event="http", request_id=rid, method=request.method, path=request.url.path,
             status=response.status_code, duration_ms=round((time.perf_counter() - started) * 1000, 1))
    return response


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz():
    # Application started and configuration loaded. No network dependency:
    # an llm7.io timeout must not take the portal out of the Service.
    ok = (STATIC / "index.html").exists() and bool(CFG["MCP_URL"])
    if not ok:
        raise HTTPException(503, "config not loaded")
    return {"status": "ready", "environment": CFG["ENVIRONMENT"]}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/docs/{doc_id}/{version}")
def doc_page(doc_id: str, version: str):
    return FileResponse(STATIC / "doc.html")


@app.get("/api/status")
def status():
    return {"cloud": cloud.snapshot(), "local": {"busy": local_slot.locked(), "waiting": local_waiting},
            "config": {"cloud_base_url": CFG["CLOUD_BASE_URL"], "cloud_model": CFG["CLOUD_MODEL"],
                       "cloud_key_set": bool(CFG["CLOUD_API_KEY"]), "local_base_url": CFG["LOCAL_BASE_URL"],
                       "local_model": CFG["LOCAL_MODEL"], "local_api": CFG["LOCAL_API"], "mcp_url": CFG["MCP_URL"],
                       "environment": CFG["ENVIRONMENT"]}}


def mcp_error(exc: Exception) -> HTTPException:
    if isinstance(exc, McpToolError):
        return HTTPException(404, str(exc))
    return HTTPException(503, "База знаний недоступна (MCP)")


@app.get("/api/sections")
async def sections():
    try:
        return await mcp("list_sections")
    except (McpToolError, McpUnavailable) as exc:
        raise mcp_error(exc) from exc


@app.get("/api/doc/{doc_id}/{version}")
async def get_doc(doc_id: str, version: str):
    try:
        return await mcp("get_doc", doc_id=doc_id, version=version)
    except (McpToolError, McpUnavailable) as exc:
        raise mcp_error(exc) from exc


@app.get("/api/search")
async def search(q: str, limit: int = 5, path: Optional[str] = None, include_archive: bool = False,
                 include_drafts: bool = False, version: Optional[str] = None):
    if not 2 <= len(q.strip()) <= 500:
        raise HTTPException(422, "Запрос должен содержать от 2 до 500 символов")
    try:
        res = await mcp("search_docs", query=q, limit=max(1, min(limit, 10)), path=path or None,
                        statuses=statuses_from(include_archive, include_drafts), version=version or None)
    except (McpToolError, McpUnavailable) as exc:
        raise mcp_error(exc) from exc
    for c in res["cards"]:
        c["url"] = rag.doc_url(c["doc_id"], c["version"], c["anchor"])
    return res


@app.post("/api/ask")
async def ask(req: AskRequest, request: Request):
    rid = request.state.request_id
    t0 = time.monotonic()
    deadline = t0 + CFG["TOTAL_TIMEOUT"]
    timings = {"mcp_ms": 0, "cloud_ms": 0, "local_ms": 0}
    calls = {"mcp": 0, "cloud": 0, "local": 0}
    trace: list[str] = []
    statuses = statuses_from(req.include_archive, req.include_drafts, req.statuses)

    # 1. retrieval: once per request; the same snapshot serves cloud and local routes
    t = time.monotonic()
    try:
        calls["mcp"] += 1
        res = await mcp("search_docs", query=req.question, limit=5, path=req.path or None,
                        statuses=statuses, version=req.version or None)
    except McpToolError as exc:
        raise HTTPException(422, str(exc)) from exc
    except McpUnavailable as exc:
        jlog(event="ask", request_id=rid, route="error", route_reason="mcp_unavailable", detail=str(exc)[:120])
        raise HTTPException(503, "База знаний недоступна (MCP)") from exc
    timings["mcp_ms"] = round((time.monotonic() - t) * 1000)
    cards = res["cards"]
    for c in cards:
        c["url"] = rag.doc_url(c["doc_id"], c["version"], c["anchor"])
    passages = rag.select_passages(cards, CFG["MAX_PASSAGES"], CFG["CONTEXT_BUDGET"])

    def finish(route: str, reason: str, answer: str, cited: list[int], extra: Optional[dict] = None):
        notes = rag.status_notes(passages, cited or [p["n"] for p in passages])
        body = {
            "request_id": rid, "route": route, "route_reason": reason, "trace": trace,
            "answer": answer, "notes": notes,
            "sources": rag.sources_for(passages, cited) if route != "search_only" else rag.sources_for(passages, []),
            "passages": [{k: p[k] for k in ("n", "doc_id", "version", "status", "anchor", "section_title", "url")} for p in passages],
            "cards": cards, "generation": res["generation"], "statuses": statuses,
            "timings": {**timings, "total_ms": round((time.monotonic() - t0) * 1000)}, "calls": calls,
            "cloud_state": cloud.snapshot()["state"], **(extra or {}),
        }
        jlog(event="ask", request_id=rid, route=route, route_reason=reason, trace=trace,
             latency_ms=body["timings"], calls=calls, cards=len(cards), passages=len(passages),
             citations=cited, generation=res["generation"], statuses=statuses, path_filter=bool(req.path))
        return body

    # 2. not enough material: do not call any model
    if not passages or cards[0]["score"] < CFG["MIN_TOP_SCORE"]:
        trace.append("retrieval:insufficient")
        return finish("search_only", "insufficient_material", rag.search_only_text(passages, "insufficient_material"), [])

    messages = rag.build_messages(req.question, passages)
    n = len(passages)

    # 3. cloud route (default for allowed requests)
    local_only = [p for p in passages if p["visibility"] == "local_only"]
    if req.private:
        trace.append("cloud:skipped:private_mode")
    elif local_only:
        trace.append(f"cloud:skipped:local_only_source:{local_only[0]['doc_id']}")
    else:
        allowed, why = await cloud.acquire()
        if not allowed:
            trace.append(f"cloud:skipped:{why}")
        else:
            trace.append(f"cloud:try:{why}")
            calls["cloud"] += 1
            t = time.monotonic()
            try:
                text, failure = await call_cloud(messages)
            except asyncio.CancelledError:
                await cloud.release_probe()
                raise
            except Exception as exc:  # noqa: BLE001 - never leave the probe flag stuck
                text, failure = None, Failure("bad_response", CFG["PAUSES"]["error"], None, type(exc).__name__)
            timings["cloud_ms"] = round((time.monotonic() - t) * 1000)
            if failure is None:
                ok, cited, problem = rag.validate_answer(text, n, CFG["STRICT_CITATIONS"])
                if ok:
                    await cloud.success()
                    trace.append("cloud:ok" + (f":{problem}" if problem else ""))
                    return finish("cloud", why, text, cited, {"citations_check": problem or "ok"})
                failure = Failure("bad_response", CFG["PAUSES"]["error"], 200, problem)
            await cloud.failure(failure)
            trace.append(f"cloud:fail:{failure.kind}:{failure.status or '-'}:pause_{round(failure.pause)}s")

    # 4. CPU fallback: same retrieval snapshot, compact prompt (first passages) for the small model
    calls["local"] += 1
    t = time.monotonic()
    n_local = min(n, rag.LOCAL_PASSAGES)
    text, status_ = await call_local(rag.build_local_messages(req.question, passages), deadline)
    timings["local_ms"] = round((time.monotonic() - t) * 1000)
    if text is not None:
        ok, cited, problem = rag.validate_answer(text, n_local, CFG["STRICT_CITATIONS"])
        if ok and not rag.language_ok(text):
            ok, problem = False, "wrong_language"
        if ok and not cited:  # model gave no [n]: the sources are the passages it was given
            cited = list(range(1, n_local + 1))
        if ok:
            trace.append("local:ok" + (f":{problem}" if problem else ""))
            reason = next((x.removeprefix("cloud:") for x in trace
                           if x.startswith(("cloud:skipped", "cloud:fail"))), "cloud_not_used")
            return finish("local", reason, text, cited, {"citations_check": problem or "ok"})
        trace.append(f"local:rejected:{problem}")
        return finish("search_only", f"answer_not_verified:{problem}", rag.search_only_text(passages, "not_verified"), [])
    trace.append(f"local:fail:{status_}")

    # 5. both models unavailable: show what was found
    return finish("search_only", "both_models_unavailable", rag.search_only_text(passages, "both_models_unavailable"), [])


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    return JSONResponse({"error": exc.detail, "request_id": getattr(request.state, "request_id", None)},
                        status_code=exc.status_code)
