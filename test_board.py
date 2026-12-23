# SPDX-License-Identifier: MPL-2.0
"""Exercise the CLI across independent processes without touching live mail."""
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).parent / "modelogue/scripts/board.py"


def call(me, *args, ok=True):
    result = subprocess.run(
        [sys.executable, SCRIPT, "--me", me, *args],
        env=dict(os.environ, HOME=home, USERPROFILE=home),
        capture_output=True, encoding="utf-8",
    )
    assert result.returncode == (0 if ok else 2), result
    return json.loads(result.stdout) if ok else result.stderr


def status(address):
    """Look up a session from a separate observer so the check cannot refresh it."""
    rows = call("Claude | compose", "sessions")
    return {s["address"].lower(): s["status"] for s in rows}[address.lower()]


with tempfile.TemporaryDirectory() as home:
    config = Path(home) / ".modelogue/models.json"
    assert call("Claude", "models")["effort"] == "low"
    assert call("Codex", "models")["model"] is None
    assert not config.parent.exists()
    config.parent.mkdir()
    config.write_text(json.dumps({
        "Codex": {"model": "future-sol", "effort": "low"},
        "Codex|Review": {"effort": "high"},
        "Claude": {"model": "opus"},
        "Claude | QA": {"model": None, "effort": None},
    }))
    settings = call("codex | REVIEW", "models")
    assert (settings["model"], settings["effort"]) == ("future-sol", "high")
    assert call("Codex | other", "models")["effort"] == "low"
    assert call("Claude | QA", "models")["model"] is None
    assert call("Claude | QA", "models")["effort"] is None
    for bad in ("{", "[]", '{"Claude":{"effort":"ultra"}}', '{"Codex":{"model":"--help"}}',
                '{"Codex":{"effrot":"low"}}', '{"Claude":{},"claude":{}}'):
        config.write_text(bad)
        call("Codex | review", "converse", "--with", "Claude | QA", "--turns", "1",
             "--budget", "1", "Test invalid configuration", ok=False)
    assert not (config.parent / "board.sqlite3").exists()
    assert call("Codex | review", "inbox") == []


with tempfile.TemporaryDirectory() as home:
    folder = Path(home)
    with patch.dict(os.environ, CODEX_HOME=home, CLAUDE_CONFIG_DIR=home):
        call("Codex", "models", "--list", ok=False)
        (folder / "models_cache.json").write_text(json.dumps(dict(fetched_at="today", models=[
            dict(slug="sol", visibility="list", supported_reasoning_levels=[dict(effort="low")]),
            dict(slug="private", visibility="hide")])))
        assert call("Codex", "models", "--list")["models"] == {"sol": ["low"]}
        assert call("Codex", "models", "--init", "sol", "--effort", "low")["model"] == "sol"
        cache = folder / "cache/model-catalog"
        cache.mkdir(parents=True)
        for index, name in enumerate(["older", "newer"], start=1):
            model = dict(id=name, thinking=dict(effort_options=[dict(id="low")]))
            data = dict(surface="cc", state=dict(model=name), config=dict(models=[model]))
            (cache / f"{index}.json").write_text(json.dumps(dict(fetchedAt=index, catalog=data)))
        assert call("Claude", "models", "--init")["model"] == "newer"
        config = folder / ".modelogue/models.json"
        previous = config.read_bytes()
        call("Claude", "models", "--init", ok=False)
        call("Claude", "models", "--init", "default", ok=False)
        call("Codex", "models", "--init", "private", ok=False)
        call("Codex", "models", "--init", "sol", "--effort", "high", ok=False)
        assert config.read_bytes() == previous
        assert call("Codex | review", "models")["model"] == "sol"
        assert not (folder / ".modelogue/board.sqlite3").exists()


def age(minutes):
    """Backdate all presence rows; the CLI has no clock override."""
    with closing(sqlite3.connect(Path(home) / ".modelogue/board.sqlite3")) as db, db:
        db.execute("UPDATE sessions SET last_seen_utc = datetime('now', ?)", (f"-{minutes} minutes",))


with tempfile.TemporaryDirectory() as home:
    sender = "Claude | compose"
    reviewer = "Codex | review"
    other = "Codex | build"
    call(sender, "send", "codex|review", "First")
    call(sender, "send", reviewer, "Second")
    assert call(other, "inbox") == []
    assert "addressed elsewhere" in call(other, "ack", "1", ok=False)
    assert [m["body"] for m in call(reviewer, "inbox")] == ["First", "Second"]
    call(reviewer, "reply", "1", "Reviewed")
    assert call(sender, "inbox")[0]["reply_to"] == 1
    call(reviewer, "ack", "2")
    assert call(reviewer, "inbox") == []
    call(sender, "send", "Codex", "Shared")
    assert call(reviewer, "inbox") == call(other, "inbox")
    call(other, "ack", "4")
    assert "claimed" in call(reviewer, "reply", "4", "Late", ok=False)
    call(other, "reply", "4", "Done")
    assert call(sender, "inbox")[1]["sender"] == other
    assert "Expected" in call("Bad | ", "inbox", ok=False)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda i: call(sender, "send", "Gemini", str(i)), range(12)))
    assert {m["body"] for m in call("Gemini | QA", "inbox", "--limit", "12")} == set(map(str, range(12)))

    # Presence tracks successful callers, never recipients or failed commands.
    call("Ghost | failed", "ack", "1", ok=False)
    call(sender, "send", "Ghost | recipient", "Nobody home")
    call("codex | REVIEW", "inbox")
    listed = call(sender, "sessions")
    assert all(set(s) == {"address", "last_seen_utc", "status"} for s in listed), listed
    names = sorted(s["address"].lower() for s in listed)
    assert names == sorted(a.lower() for a in (sender, reviewer, other, "Gemini | QA")), names
    assert status(reviewer) == "recent"
    age(4)
    assert status(reviewer) == "recent"
    age(6)
    assert status(reviewer) == "idle"
    call(reviewer, "leave")
    assert status(reviewer) == "offline"
    assert status(other) == "idle"

    pending = [call(sender, "send", reviewer, body)["queued"] for body in ("Ack me", "Reply to me")]
    for command in (
        ["inbox"], ["history"], ["send", sender, "Hello"],
        ["ack", str(pending[0])], ["reply", str(pending[1]), "Hi"],
    ):
        call(reviewer, "leave")
        assert status(reviewer) == "offline", command
        call(reviewer, *command)
        assert status(reviewer) == "recent", command
    call(reviewer, "leave")
    call(reviewer, "sessions")
    assert status(reviewer) == "offline"
    call(reviewer, "ack", "999999", ok=False)
    assert status(reviewer) == "offline"

    # History exposes only this session's mail and unclaimed shared mail.
    me, sibling = "Nova | one", "Nova | two"
    peer, claimer = "Vega | a", "Vega | b"

    def queue(source, target, body):
        return call(source, "send", target, body)["queued"]

    def history(viewer, *args):
        return [m["id"] for m in call(viewer, "history", *args)]

    sent = queue(me, peer, "Sent")
    direct = queue(peer, me, "Direct")
    shared = queue(peer, "Nova", "Shared pending")
    mine = queue(peer, "Nova", "Shared, claimed by me")
    stolen = queue(peer, "Nova", "Shared, claimed by sibling")
    sibling_direct = queue(peer, sibling, "Sibling only")
    sibling_sent = queue(sibling, peer, "Sent by sibling")
    outgoing = queue(me, "Vega", "Shared, claimed by peer")
    def full_history(viewer, *args):
        return history(viewer, "--limit", "100", *args)

    assert stolen in full_history(me)
    call("nova | ONE", "ack", str(mine))
    call(sibling, "ack", str(stolen))
    assert outgoing in full_history(peer)
    call(claimer, "ack", str(outgoing))

    before = call(me, "inbox")
    assert [m["id"] for m in before] == [direct, shared]
    assert full_history(me) == [sent, direct, shared, mine, outgoing]
    assert full_history("nova | ONE") == [sent, direct, shared, mine, outgoing]
    assert full_history(sibling) == [shared, stolen, sibling_direct, sibling_sent]
    assert full_history(claimer) == [outgoing]
    assert outgoing not in full_history(peer)
    assert stolen in full_history(peer)

    assert full_history(me, "--with", peer) == [sent, direct, shared, mine]
    assert full_history(me, "--with", "VEGA|A") == [sent, direct, shared, mine]
    assert full_history(me, "--with", "Vega") == [outgoing]
    assert full_history(me, "--with", claimer) == [outgoing]
    assert full_history(me, "--with", "vega | B") == [outgoing]
    assert full_history(me, "--with", sibling) == []
    assert call(me, "inbox") == before
    call(me, "ack", str(direct))
    assert direct in full_history(me)

    # Pages hold the newest matches, displayed oldest-first.
    writer, reader = "Pager | writer", "Pager | reader"
    old = queue(writer, "Archive | old", "Older than one page")
    with ThreadPoolExecutor(4) as pool:
        ids = sorted(pool.map(lambda i: queue(writer, reader, str(i)), range(25)))
    assert history(reader) == ids[-3:]
    assert [m["id"] for m in call(reader, "inbox")] == ids[:3]
    assert history(reader, "--limit", "20") == ids[-20:]
    assert history(reader, "--limit", "1") == ids[-1:]
    assert history(reader, "--limit", "100") == ids
    assert history(reader, "--before", str(ids[10]), "--limit", "4") == ids[6:10]
    assert history(reader, "--before", str(ids[0])) == []
    call(reader, "history", "--before", "not-an-id", ok=False)
    huge = str(2**63)
    for command in (["history", "--before", huge], ["ack", huge], ["reply", huge, "Hi"]):
        assert "message ID" in call(reader, *command, ok=False)
    assert history(writer, "--with", "Archive | old", "--limit", "1") == [old]
    for limit in ("0", "101"):
        call(reader, "history", "--limit", limit, ok=False)

    # Compact output is the same mail as a header plus rows, and claims nothing.
    fields = ["id", "sender", "recipient", "reply_to", "handled_by", "body"]

    def compact(viewer, *args):
        full = call(viewer, *args)
        packed = call(viewer, *args, "--compact")
        assert packed == ([fields] + [[m[f] for f in fields] for m in full] if full else []), packed
        assert call(viewer, *args) == full
        return packed

    assert compact("Empty | one", "inbox") == compact("Empty | one", "history") == []
    tricky = 'Žluťoučký 🐎 "quoted", \'single\' \\ [1,2]\nnext\tline'
    asked = queue("Quill | a", "Reed | b", "Question")
    answer = call("Reed | b", "reply", str(asked), tricky)["queued"]
    pooled = queue("Reed | b", "Quill", tricky)
    unread = [
        [answer, "Reed | b", "Quill | a", asked, None, tricky],
        [pooled, "Reed | b", "Quill", None, None, tricky],
    ]
    assert compact("Quill | a", "inbox") == [fields, *unread]
    assert compact("Quill | a", "inbox", "--limit", "1") == [fields, unread[0]]
    assert compact("Quill | c", "inbox") == [fields, unread[1]]
    assert compact("Quill | a", "history") == [
        fields, [asked, "Quill | a", "Reed | b", None, "Reed | b", "Question"], *unread]
    compact(reader, "inbox")
    page = compact(reader, "history", "--with", writer, "--before", str(ids[10]), "--limit", "4")
    assert [row[0] for row in page[1:]] == ids[6:10]
    assert compact(reader, "history", "--before", str(ids[0])) == []

    # --new advances a cursor per caller, action and peer. --after replays without moving it.
    def seen(viewer, *args):
        return [m["id"] for m in call(viewer, *args)]

    fresh, twin = "Orla | one", "Orla | two"
    ana, ben = "Pike | a", "Pike | b"
    for action in ("inbox", "history"):
        assert seen(fresh, action, "--new") == seen(fresh, action, "--after", "0") == []
    batch = [queue(source, fresh, "Batch") for source in (ana, ben, ana, ben, ana)]
    for action in ("inbox", "history"):
        assert seen(fresh, action, "--new", "--limit", "2") == batch[:2]
        assert seen(fresh, action, "--after", "0", "--limit", "5") == batch
        assert seen("orla | ONE", action, "--after", str(batch[0]), "--limit", "2") == batch[1:3]
        assert seen(fresh, action, "--limit", "5") == batch
        assert seen("orla | ONE", action, "--new", "--limit", "2") == batch[2:4]
        assert seen(fresh, action, "--new") == batch[4:]
        assert seen(fresh, action, "--new") == seen(fresh, action, "--after", str(batch[-1])) == []

    assert history(fresh, "--with", ana, "--new", "--limit", "1") == batch[:1]
    assert history(fresh, "--with", "PIKE|A", "--new") == [batch[2], batch[4]]
    assert history(fresh, "--with", ben, "--after", "0") == batch[1::2]
    assert history(fresh, "--with", ben, "--new") == batch[1::2]
    late = queue(ana, fresh, "Late")
    assert history(fresh, "--with", ben, "--new") == []
    assert history(fresh, "--with", ana, "--new") == [late]
    assert history(fresh, "--new") == seen(fresh, "inbox", "--new") == [late]

    # Sessions keep separate cursors over shared mail, and claims still hide it.
    open_one, taken, open_two = [queue(ana, "Orla", "Shared") for _ in range(3)]
    call(twin, "ack", str(taken))
    for viewer in (fresh, twin):
        assert seen(viewer, "inbox", "--new") == [open_one, open_two]
    assert history(fresh, "--new") == [open_one, open_two]
    assert history(twin, "--new") == [open_one, taken, open_two]
    call(fresh, "ack", str(open_one))
    assert seen(fresh, "inbox", "--after", str(late)) == [open_two]
    assert history(fresh, "--after", str(late)) == [open_one, open_two]
    assert history(twin, "--after", "0") == [taken, open_two]

    packed_id = queue(ana, fresh, tricky)
    for action in ("inbox", "history"):
        expected = [fields, [packed_id, ana, fresh, None, None, tricky]]
        assert compact(fresh, action, "--after", str(open_two)) == expected
        assert call(fresh, action, "--new", "--compact") == expected
        assert call(fresh, action, "--new", "--compact") == []
        for options in (["--new", "--after", "0"], ["--new", "--before", "9"],
                        ["--after", "0", "--before", "9"], ["--after", "-1"], ["--after", huge]):
            call(fresh, action, *options, ok=False)

    # A late claim can add an older shared item to a named peer's history.
    delayed = queue(ana, "Orla", "Unassigned")
    newer = queue(ana, fresh, "Direct")
    history(ana, "--with", fresh, "--new", "--limit", "100")
    assert history(ana, "--with", fresh, "--new") == []
    call(fresh, "ack", str(delayed))
    assert history(ana, "--with", fresh, "--after", str(newer)) == []
    assert history(ana, "--with", fresh, "--new") == [delayed]
    assert history(ana, "--with", fresh, "--new") == []
    assert full_history(ana, "--with", "Orla", "--new")[-1] == delayed
    assert history(ana, "--with", "Orla", "--new") == []

    # --wait blocks until matching mail or timeout, and never claims.
    def wait_inbox(viewer, seconds, *args, during=None, action="inbox"):
        """Call during(process) once the listener is registered."""
        process = subprocess.Popen(
            [sys.executable, SCRIPT, "--me", viewer, action, "--wait", str(seconds), *args],
            env=dict(os.environ, HOME=home, USERPROFILE=home),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
        )
        try:
            if during:
                deadline = time.monotonic() + 15
                while not listening(viewer):
                    assert process.poll() is None, process.communicate()
                    assert time.monotonic() < deadline, "Listener never registered"
                    time.sleep(0.05)
                during(process)
            output, errors = process.communicate(timeout=10)
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
        assert process.returncode == 0, errors
        assert not listening(viewer)
        return json.loads(output)

    def listening(viewer):
        with closing(sqlite3.connect(Path(home) / ".modelogue/board.sqlite3")) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'listeners'").fetchone():
                return False
            return db.execute("SELECT 1 FROM listeners WHERE address = ? COLLATE NOCASE",
                              (viewer,)).fetchone() is not None

    for seconds in ("0", "-1", "86401", "1.5", "soon"):
        call("Wren | args", "inbox", "--wait", seconds, ok=False)

    # The recovery interval exceeds the process timeout, so only a signal can pass.
    ready = queue(ana, "Wren | queued", "Already here")
    for _ in range(2):
        assert [m["id"] for m in wait_inbox("Wren | queued", 60)] == [ready]
    assert [m["id"] for m in wait_inbox("Wren | queued", 60, "--new")] == [ready]
    started = time.monotonic()
    assert wait_inbox("Wren | queued", 1, "--new") == []
    assert time.monotonic() - started >= 0.9
    assert seen("Wren | queued", "inbox") == [ready]

    for viewer, target, options in (
        ("Wren | direct", "wren|DIRECT", []), ("Lark | shared", "Lark", []),
        ("Wren | new", "Wren | new", ["--new"]),
    ):
        if options:
            queue(ana, viewer, "Seen before waiting")
            assert len(seen(viewer, "inbox", "--new")) == 1
        delivered = []

        def deliver(process):
            queue(ana, "Wren | elsewhere", "Unrelated")
            queue(viewer, ana, "Outgoing")
            time.sleep(0.5)
            assert process.poll() is None, "Unrelated mail ended the wait"
            delivered.append(queue(ana, target, "Delayed"))

        received = wait_inbox(viewer, 60, *options, during=deliver)
        assert [m["id"] for m in received] == delivered, received
        assert received[0]["handled_by"] is None
        assert seen(viewer, "inbox")[-1:] == delivered
        if options:
            assert seen(viewer, "inbox", "--new") == []

    sleeper = "Finch | worker"
    wake = ["--from", ana, "--", sys.executable, "-c", "import sys;print(sys.stdin.read())"]

    def trigger(process):
        duplicate = call(sleeper.upper(), "wake", "--wait", "1", *wake, ok=False)
        assert "wake lock" in duplicate
        with closing(sqlite3.connect(Path(home) / ".modelogue/board.sqlite3")) as db:
            port = db.execute("SELECT port FROM listeners WHERE address = ?", (sleeper,)).fetchone()[0]
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(b"not a message", ("127.0.0.1", port))
        queue(ben, sleeper, "Wrong sender")
        queue(ana, "Finch", "Shared mail")
        assert process.poll() is None
        queue(ana, sleeper, tricky)

    event = wait_inbox(sleeper, 60, *wake, action="wake", during=trigger)
    assert event["body"] == tricky and event["sender"] == ana
    assert event["id"] in seen(sleeper, "inbox")
    assert wait_inbox(sleeper, 1, *wake, action="wake") == []
    retry = queue(ana, sleeper, "Retry")
    call(sleeper, "wake", "--wait", "1", *wake[:-1], "raise SystemExit(2)", ok=False)
    assert wait_inbox(sleeper, 1, *wake, action="wake")["id"] == retry
    call("Finch", "wake", "--wait", "1", *wake, ok=False)
    call(sleeper, "wake", "--wait", "1", "--from", ana, ok=False)
    call(reader, "inbox", "--limit", "0", ok=False)
    call(reader, "send", writer, "bad", "--max-tokens", "0", ok=False)
    try:
        import tiktoken
    except ImportError:
        assert "tiktoken" in call(reader, "send", writer, "no fallback", "--max-tokens", "5", ok=False)
        print("Token counting unavailable. Checked missing dependency handling.")
    else:
        body = tricky + " <|endoftext|>"
        size = len(tiktoken.get_encoding("o200k_base").encode_ordinary(body))
        budget = ["--max-tokens", str(size - 1)]
        assert "Nothing sent" in call(reader, "reply", str(ids[0]), body, *budget, ok=False)
        assert call(reader, "inbox")[0]["id"] == ids[0]
        assert "Nothing sent" in call(reader, "send", writer, body, *budget, ok=False)
        assert call(writer, "inbox") == []
        call(reader, "reply", str(ids[0]), body, "--max-tokens", str(size), "--tokens")
        assert call(writer, "inbox", "--tokens")[0]["body"] == body
        print("Token budgets passed")
    print("Inbox, routing, replies, claims, concurrent sends, sessions, history, compact, wait and wake passed")
