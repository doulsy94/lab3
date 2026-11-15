"""MCP server of the «Линия» knowledge base (Streamable HTTP, MCP Python SDK 1.x).

Tools: list_sections, search_docs, get_doc. Endpoint: http://<host>:8000/mcp
Extra plain HTTP endpoints: /healthz (process alive), /readyz (index opens and answers).
"""
import json
import logging
import os
import time
from typing import Annotated, Optional

import uvicorn
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field

from kbindex import KnowledgeBase

DB_PATH = os.getenv("KB_DB", "data/kb.sqlite")
MCP_TOKEN = os.getenv("MCP_TOKEN", "")
ALLOWED_ORIGINS = {o.strip() for o in os.getenv("MCP_ALLOWED_ORIGINS", "").split(",") if o.strip()}
PORT = int(os.getenv("PORT", "8000"))

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(message)s")
log = logging.getLogger("kb-mcp")

kb = KnowledgeBase(DB_PATH)
server = FastMCP("line-kb", host="0.0.0.0", port=PORT, stateless_http=True, json_response=True)


# ------------------------------------------------------------------ contract
class Passage(BaseModel):
    chunk_id: str
    anchor: str
    section_title: str
    text: str
    score: float


class Card(BaseModel):
    rank: int
    doc_id: str
    version: str
    title: str
    status: str
    visibility: str
    path: str
    date: str
    score: float
    links: list[str]
    replaces: Optional[str]
    anchor: str
    excerpt: str
    passages: list[Passage]


class SearchResult(BaseModel):
    generation: str = Field(description="Версия индекса (первые символы SHA-256 корпуса)")
    query_terms: int
    statuses: list[str]
    path: Optional[str]
    total_matches: int
    cards: list[Card]


class DocRef(BaseModel):
    doc_id: str
    version: str
    title: str
    status: str
    visibility: str


class Subsection(BaseModel):
    id: str
    title: str
    path: str
    documents: list[DocRef]


class Section(BaseModel):
    id: str
    title: str
    subsections: list[Subsection]


class SectionTree(BaseModel):
    generation: str
    sections: list[Section]


class DocSection(BaseModel):
    anchor: str
    title: str
    body: str
    unsafe: bool = Field(description="Фрагмент с внедрённой инструкцией: только для показа в карточке")


class OtherVersion(BaseModel):
    version: str
    status: str


class Document(BaseModel):
    generation: str
    doc_id: str
    version: str
    title: str
    status: str
    date: str
    owner: str
    visibility: str
    path: str
    replaces: Optional[str]
    links: list[str]
    other_versions: list[OtherVersion]
    sections: list[DocSection]


def _log(tool: str, started: float, **extra) -> None:
    # Query texts are never logged, only sizes and timings.
    log.info(json.dumps({"event": "tool_call", "tool": tool,
                         "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                         "generation": kb.generation, **extra}, ensure_ascii=False))


# ------------------------------------------------------------------ tools
@server.tool()
def list_sections() -> SectionTree:
    """Дерево базы знаний: разделы -> подразделы -> карточки (ID, название, версия, статус)."""
    started = time.perf_counter()
    tree = kb.list_sections()
    _log("list_sections", started, sections=len(tree["sections"]))
    return SectionTree.model_validate(tree)


@server.tool()
def search_docs(
    query: Annotated[str, Field(min_length=2, max_length=500, description="Вопрос или ключевые слова")],
    limit: Annotated[int, Field(ge=1, le=10, description="Сколько карточек вернуть (по умолчанию 5)")] = 5,
    path: Annotated[Optional[str], Field(description="Фильтр по пути: 'Раздел' или 'Раздел/Подраздел'")] = None,
    statuses: Annotated[Optional[list[str]], Field(description="Статусы: Действует (по умолчанию), Архив, Черновик")] = None,
    version: Annotated[Optional[str], Field(description="Точная редакция, например 2.0")] = None,
) -> SearchResult:
    """Полнотекстовый поиск (SQLite FTS5 + BM25). Фильтры по пути, статусу и версии
    применяются до ранжирования; несколько попаданий в один документ дают одну карточку."""
    started = time.perf_counter()
    res = kb.search(query, limit=limit, path=path, statuses=statuses, version=version)
    _log("search_docs", started, cards=len(res["cards"]), statuses=res["statuses"], path_filter=bool(path))
    return SearchResult.model_validate(res)


@server.tool()
def get_doc(
    doc_id: Annotated[str, Field(description="ID карточки, например M-05")],
    version: Annotated[str, Field(description="Редакция, например 2.0 (обязательна)")],
) -> Document:
    """Открыть конкретную редакцию карточки: метаданные, секции и ссылки.
    Отсутствующая редакция возвращает явную ошибку."""
    started = time.perf_counter()
    try:
        doc = kb.get_doc(doc_id, version)
    except ValueError:
        _log("get_doc", started, found=False)
        raise
    _log("get_doc", started, found=True, status=doc["status"])
    return Document.model_validate(doc)


# ------------------------------------------------------------------ HTTP guard
async def _send_json(send, status: int, payload: dict) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


class Guard:
    """Health endpoints + service token and Origin checks in front of /mcp."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            path = scope["path"]
            if path == "/healthz":
                return await _send_json(send, 200, {"status": "ok"})
            if path == "/readyz":
                try:
                    kb.con.execute("SELECT count(*) FROM docs").fetchone()
                    return await _send_json(send, 200, {"status": "ready", "generation": kb.generation,
                                                        "corpus_sha256": kb.meta["corpus_sha256"]})
                except Exception as exc:  # noqa: BLE001
                    return await _send_json(send, 503, {"status": "not ready", "error": type(exc).__name__})
            if path.startswith("/mcp"):
                headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
                origin = headers.get("origin")
                if origin and origin not in ALLOWED_ORIGINS:
                    return await _send_json(send, 403, {"error": "origin not allowed"})
                if MCP_TOKEN and headers.get("authorization") != f"Bearer {MCP_TOKEN}":
                    return await _send_json(send, 401, {"error": "missing or invalid service token"})
        await self.app(scope, receive, send)


if __name__ == "__main__":
    log.info(json.dumps({"event": "start", "generation": kb.generation, "corpus_sha256": kb.meta["corpus_sha256"],
                         "auth": bool(MCP_TOKEN)}))
    uvicorn.run(Guard(server.streamable_http_app()), host="0.0.0.0", port=PORT, access_log=False)
