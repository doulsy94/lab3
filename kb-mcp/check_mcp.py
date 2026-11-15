"""Independent MCP client check: initialize -> tools/list -> tools/call.

Usage:
  MCP_URL=http://127.0.0.1:8000/mcp MCP_TOKEN=... python check_mcp.py
Exit code 0 when every check passes. The output is meant to be saved for the report.
"""
import asyncio
import inspect
import json
import os
import sys

import httpx
from mcp import ClientSession
from mcp.client import streamable_http as sh

URL = os.getenv("MCP_URL", "http://127.0.0.1:8000/mcp")
TOKEN = os.getenv("MCP_TOKEN", "")
K01 = "Сколько активных подписчиков помещается в закрытый канал сейчас? Влияют ли непринятые приглашения?"


def transport():
    headers = {"Authorization": f"Bearer {TOKEN}"} if TOKEN else {}
    fn = getattr(sh, "streamable_http_client", None)
    if fn and "http_client" in inspect.signature(fn).parameters:
        return fn(URL, http_client=httpx.AsyncClient(headers=headers, timeout=10))
    return sh.streamablehttp_client(URL, headers=headers, timeout=10)


def check(ok: bool, label: str) -> bool:
    print(("PASS " if ok else "FAIL ") + label)
    return ok


async def main() -> int:
    results = []
    async with transport() as (reader, writer, _):
        async with ClientSession(reader, writer) as session:
            init = await session.initialize()
            print("server:", init.serverInfo.name, "| protocol:", init.protocolVersion)

            tools = (await session.list_tools()).tools
            print("tools/list:")
            for t in tools:
                print(f"  - {t.name}: required={t.inputSchema.get('required', [])} "
                      f"props={list(t.inputSchema.get('properties', {}))}")
            results.append(check({t.name for t in tools} >= {"search_docs", "get_doc", "list_sections"},
                                 "three tools registered"))

            tree = (await session.call_tool("list_sections", {})).structuredContent
            subs = sum(len(s["subsections"]) for s in tree["sections"])
            results.append(check(len(tree["sections"]) == 6 and subs == 12, f"list_sections: 6 sections / {subs} subsections"))

            res = await session.call_tool("search_docs", {"query": K01, "limit": 5})
            cards = res.structuredContent["cards"]
            keys = [f"{c['doc_id']}@{c['version']}" for c in cards]
            print("  search_docs K01 ->", keys, "| generation", res.structuredContent["generation"])
            results.append(check(not res.isError and "M-05@2.0" in keys, "search_docs(K01) returns M-05@2.0"))

            arch = await session.call_tool("get_doc", {"doc_id": "M-05", "version": "1.1"})
            st = arch.structuredContent
            print("  get_doc M-05@1.1 ->", st["status"], "|", st["sections"][0]["body"][:90], "...")
            results.append(check(not arch.isError and st["status"] == "Архив", "get_doc(M-05, 1.1) status = Архив"))

            cur = await session.call_tool("get_doc", {"doc_id": "M-05", "version": "2.0"})
            results.append(check(cur.structuredContent["status"] == "Действует", "get_doc(M-05, 2.0) status = Действует"))

            bad = await session.call_tool("get_doc", {"doc_id": "M-05", "version": "9.9"})
            text = " ".join(getattr(c, "text", "") for c in bad.content)
            print("  get_doc M-05@9.9 ->", text[:120])
            results.append(check(bad.isError, "get_doc(M-05, 9.9) returns an explicit error"))

    print(json.dumps({"passed": sum(results), "total": len(results)}))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
