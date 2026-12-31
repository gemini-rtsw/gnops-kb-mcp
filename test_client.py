"""Smoke-test a running gnops-kb server: instructions, the core gate, tools, prompts, a proposal.

  python test_client.py http://HOST:8002/mcp [--submit]

Checks that proposals without a header, with a fake password or with personal data
are rejected.
With --submit it also makes a real test proposal: a branch (and a pull request
when the server has a token) on the server's notes remote. Use it only against
a test server; on the live server the branch lands in gnops-kb-notes.
Needs the mcp package (pip install -r requirements.txt).
"""

import asyncio
import json
import re
import sys

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def call(s: ClientSession, tool: str, args: dict):
    res = await s.call_tool(tool, args)
    sc = res.structured_content
    if sc is not None:
        data = sc.get("result", sc)  # non-dict returns are wrapped as {"result": ...}
    else:
        data = res.content[0].text if res.content else ""
    print(f"{tool}({json.dumps(args)[:80]}) -> {'ERROR ' if res.is_error else ''}{json.dumps(data)[:400]}")
    return data


BRIEFING = """---
title: Test system
description: smoke-test briefing from test_client.py
folders: kbtest
---
## What it is
<!-- tags: type=CATEGORY -->
A briefing written by test_client.py.
"""


async def main(url: str, submit: bool):
    async with streamable_http_client(url) as (read, write):
        async with ClientSession(read, write) as s:
            init = await s.initialize()
            print("server:", init.server_info.name)
            print("instructions:\n" + (init.instructions or "")[:600] + "\n")
            # The design reminder must be in the first 4000 characters: Claude Code
            # truncates server instructions at about 4k.
            head = (init.instructions or "")[:4000]
            assert "Design rule:" in head, "design reminder missing from the first 4000 chars of instructions"
            print(f"design reminder: ok ({len(init.instructions or '')} chars of instructions)")
            tools = [t.name for t in (await s.list_tools()).tools]
            print("tools:  ", tools)
            print("prompts:", [p.name for p in (await s.list_prompts()).prompts])
            await call(s, "list_briefings", {})                       # refused: no key
            await call(s, "list_briefings", {"core_key": "0000-0000"})  # refused: wrong key
            frags, part, version = [], 1, ""
            while True:
                text = await call(s, "get_core", {"part": part, "version": version})
                frags.append(re.search(r"Core key fragment \d+: (\w+)", text)[1])
                version = re.search(r"core version (\w+)", text)[1]
                print(f"  part {part}: {len(text)} chars")
                if "That was the last part" in text:
                    break
                part += 1
            await call(s, "get_core", {"part": 2, "version": "00000000"})  # refused: unknown version
            k = {"core_key": "-".join(frags)}
            print("  core_key:", k["core_key"])
            await call(s, "list_briefings", k)
            if "find" in tools:                                       # CORE_MODE=small
                await call(s, "start_task", {"task": "epics-base pin el8", "sizes": "notes=1", "share": "none", **k})
                await call(s, "find", {"situation": "epics-base pin el8", "sizes": "notes=1", "share": "none", **k})
                await call(s, "find", {"situation": "epics-base pin el8", "sizes": "notes=1", "share": "none"})  # refused: no key
            else:
                await call(s, "search_notes", {"query": "co-authored", **k})
                await call(s, "search_notes", {"query": "epics-base pin el8", **k})
            await call(s, "list_notes", {"system": "vme-iocs", **k})
            await call(s, "get_note", {"path": "TEAM.md", **k})
            if submit:
                rules = await call(s, "get_note", {"path": "DISTILL.md", **k})
                kind = (re.search(r"(?m)^The categories:\n- ([\w-]+):", rules) or [0, "none"])[1]
                await call(s, "submit_notes", {
                    "title": "Test proposal", "summary": "from test_client.py", "author": "test", **k,
                    "changes": [{"path": "briefings/kbtest.md", "content": BRIEFING.replace("CATEGORY", kind)}]})
            await call(s, "submit_notes", {
                "title": "Must be rejected", "summary": "header check", "author": "test", **k,
                "changes": [{"path": "notes/kbtest/y.md", "content": "# No header\n"}]})
            await call(s, "submit_notes", {
                "title": "Must be rejected", "summary": "secret check", "author": "test", **k,
                "changes": [{"path": "notes/kbtest/x.md",
                             "content": "---\ntitle: x\ndescription: x\n---\ndb password = hunter22\n"}]})
            await call(s, "submit_notes", {
                "title": "Must be rejected", "summary": "personal data check", "author": "test", **k,
                "changes": [{"path": "notes/kbtest/z.md",
                             "content": "---\ntitle: z\ndescription: z\n---\nmail jane.doe@example.org, 520-318-8000\n"}]})
            p = await s.get_prompt("distill", {})
            print("distill prompt:", p.messages[0].content.text[:120].replace("\n", " "), "...")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--submit"]
    if len(args) != 1:
        sys.exit(__doc__)
    asyncio.run(main(args[0], "--submit" in sys.argv))
