"""Small MCP client wrapper (MCP Python SDK 1.x, Streamable HTTP).

Works with both client entry points of the 1.x line:
`streamable_http_client(url, http_client=...)` (newer) and
`streamablehttp_client(url, headers=..., timeout=...)` (older alias).
"""
from __future__ import annotations

import asyncio
import inspect
from contextlib import asynccontextmanager
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client import streamable_http as _sh


class McpToolError(Exception):
    """The tool ran and reported an error (isError=true), e.g. unknown version."""


class McpUnavailable(Exception):
    """Transport problem: connection refused, timeout, HTTP 401/404/406..."""


def _new_style() -> bool:
    fn = getattr(_sh, "streamable_http_client", None)
    return fn is not None and "http_client" in inspect.signature(fn).parameters


@asynccontextmanager
async def mcp_session(url: str, token: str = "", timeout: float = 5.0):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if _new_style():
        async with httpx.AsyncClient(headers=headers, timeout=httpx.Timeout(timeout)) as http:
            async with _sh.streamable_http_client(url, http_client=http) as (reader, writer, _):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    yield session
    else:
        async with _sh.streamablehttp_client(url, headers=headers, timeout=timeout) as (reader, writer, _):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                yield session


def _error_text(result) -> str:
    parts = [getattr(c, "text", "") for c in (result.content or [])]
    return " ".join(p for p in parts if p).strip() or "tool error"


async def call_tool(url: str, name: str, args: dict[str, Any], token: str = "", timeout: float = 5.0) -> dict:
    """Open a session, call one tool, return structuredContent (dict)."""
    try:
        async with mcp_session(url, token, timeout) as session:
            result = await session.call_tool(name, {k: v for k, v in args.items() if v is not None})
    except McpToolError:
        raise
    except BaseException as exc:  # anyio wraps transport errors in ExceptionGroup
        if isinstance(exc, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
            raise
        raise McpUnavailable(f"{type(exc).__name__}: {exc}"[:300]) from exc
    if result.isError:
        raise McpToolError(_error_text(result))
    data = result.structuredContent
    if data is None:
        raise McpUnavailable("tool returned no structuredContent")
    # FastMCP wraps non-object return types as {"result": ...}
    return data.get("result", data) if isinstance(data, dict) and set(data) == {"result"} else data
