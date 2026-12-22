# SPDX-License-Identifier: MPL-2.0
"""Drive the stdio MCP server with an MCP client on a disposable board."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent / "modelogue/scripts"
A, B, C = "Codex | a", "Claude | b", "Gemini | c"
TOOLS = {"send", "reply", "ack", "inbox", "history", "sessions", "models"}


def cli(me, *args):
    result = subprocess.run([sys.executable, SCRIPTS / "board.py", "--me", me, *map(str, args)],
                            env=environment, capture_output=True, encoding="utf-8")
    assert result.returncode == 0, result
    return json.loads(result.stdout)


def server(*args):
    return [str(SCRIPTS / "mcp_server.py"), "--me", *args]


async def connected(args, check):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    settings = StdioServerParameters(command=sys.executable, args=server(*args), env=environment)
    async with stdio_client(settings) as streams, ClientSession(*streams) as session:
        await session.initialize()

        async def call(name, ok=True, **arguments):
            # Field names differ between SDK versions. The wire format does not.
            result = (await session.call_tool(name, arguments)).model_dump(by_alias=True)
            text = result["content"][0]["text"]
            assert bool(result.get("isError")) != ok, result
            return json.loads(text) if ok else text

        await check(session, call)


async def exchange(session, call):
    listed = [tool.model_dump(by_alias=True) for tool in (await session.list_tools()).tools]
    assert {tool["name"] for tool in listed} == TOOLS, listed
    for tool in listed:
        # Identity, commands and settings changes belong to the local operator.
        assert not {"me", "sender", "command", "init"} & set(tool["inputSchema"]["properties"]), tool

    def ids(page):
        return [row[0] for row in page["messages"][1:]]

    tricky = 'Žluťoučký 🐎 "quoted"\nnext\tline $(whoami)'
    first = (await call("send", to=B, body=tricky))["queued"]
    assert cli(B, "inbox")[0]["body"] == tricky
    answer = cli(B, "reply", first, tricky)["queued"]
    page = await call("inbox")
    assert page["messages"] == [["id", "sender", "recipient", "reply_to", "handled_by", "body"],
                                [answer, B, A, first, None, tricky]]

    # Reads leave saved progress alone until the client returns the receipt.
    page = await call("inbox", new=True)
    assert ids(page) == [answer]
    assert [row["id"] for row in cli(A, "inbox", "--new")] == [answer]
    root = cli(B, "send", A, "Group", "--cc", C)["queued"]
    page = await call("history", thread=root, new=True)
    assert ids(page) == [root]
    assert ids(await call("history", thread=root, new=True, receipt=page["receipt"])) == []
    assert cli(A, "history", "--thread", root, "--new") == []

    # Each group member handles its own copy.
    await call("ack", id=root)
    assert [row["id"] for row in cli(C, "inbox")] == [root]
    await call("reply", id=answer, body="Thanks")
    assert (await call("inbox"))["messages"] == []

    assert {row["address"] for row in await call("sessions")} == {A, B, C}
    assert (await call("models"))["model"] is None

    before = cli(B, "inbox", "--limit", 100)
    for name, arguments in (
        ("send", dict(to="x | y | z", body="hi")), ("send", dict(to=B, body=" ")), ("send", dict(to=B)),
        ("ack", dict(id="soon")), ("ack", dict(id=0)), ("ack", dict(id=999)), ("inbox", dict(limit=101)),
        ("inbox", dict(new=True, after=0)), ("inbox", dict(receipt="unknown")),
        ("history", dict(peer=B, thread=root)),
    ):
        assert await call(name, ok=False, **arguments), name
    assert "Empty message" in await call("send", ok=False, to=B, body=" ")
    assert cli(B, "inbox", "--limit", 100) == before


async def discussion(session, call):
    names = {tool.name for tool in (await session.list_tools()).tools}
    assert names == TOOLS | {"discuss"}, names
    # Rejected before any client starts. Without tiktoken the missing tokenizer is reported first.
    error = await call("discuss", ok=False, peer=B, task="x", turns=3, budget=10, usage_limit=10)
    assert "remaining" in error or "tiktoken" in error, error


def clean_stdio():
    """Stdout carries protocol messages only, including after a failed call."""
    requests = [
        dict(id=1, method="initialize", params=dict(protocolVersion="2025-06-18", capabilities={},
             clientInfo=dict(name="smoke", version="0"))),
        dict(method="notifications/initialized"),
        dict(id=2, method="tools/call", params=dict(name="inbox", arguments={})),
        dict(id=3, method="tools/call", params=dict(name="ack", arguments=dict(id=999))),
    ]
    process = subprocess.Popen([sys.executable, *server(A)], env=environment, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8")
    try:
        replies = []
        for request in requests:
            process.stdin.write(json.dumps(dict(jsonrpc="2.0", **request)) + "\n")
            process.stdin.flush()
            if "id" in request:
                replies.append(json.loads(process.stdout.readline()))
        rest, _ = process.communicate(timeout=20)
    finally:
        process.kill()
    assert [reply["id"] for reply in replies] == [1, 2, 3] and rest == "", (replies, rest)
    assert process.returncode == 0


with tempfile.TemporaryDirectory() as home:
    environment = dict(os.environ, HOME=home, USERPROFILE=home)
    for bad in (["a | b | c"], [A, "--discuss-turns", "2"], ["Codex", "--discuss-turns", "2",
                "--discuss-budget", "9", "--discuss-usage", "9"]):
        result = subprocess.run([sys.executable, *server(*bad)], env=environment, stdin=subprocess.DEVNULL,
                                capture_output=True, encoding="utf-8")
        assert result.returncode == 2 and not result.stdout, result
    try:
        import mcp
    except ImportError:
        result = subprocess.run([sys.executable, *server(A)], env=environment, stdin=subprocess.DEVNULL,
                                capture_output=True, encoding="utf-8")
        assert result.returncode == 2 and not result.stdout and "pip install mcp" in result.stderr, result
        print("MCP SDK unavailable. Checked missing dependency handling.")
    else:
        asyncio.run(connected([A], exchange))
        limits = ["--discuss-turns", "2", "--discuss-budget", "100", "--discuss-usage", "1000"]
        asyncio.run(connected([A, *limits], discussion))
        clean_stdio()
        print("MCP discovery, cross-client handoff, receipts, validation and clean stdio passed")
