"""Exercise the CLI across independent processes without touching live mail."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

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
    assert {m["body"] for m in call("Gemini | QA", "inbox")} == set(map(str, range(12)))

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
        ["inbox"], ["sessions"], ["history"], ["send", sender, "Hello"],
        ["ack", str(pending[0])], ["reply", str(pending[1]), "Hi"],
    ):
        call(reviewer, "leave")
        assert status(reviewer) == "offline", command
        call(reviewer, *command)
        assert status(reviewer) == "recent", command
    call(reviewer, "leave")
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
    assert stolen in history(me)
    call("nova | ONE", "ack", str(mine))
    call(sibling, "ack", str(stolen))
    assert outgoing in history(peer)
    call(claimer, "ack", str(outgoing))

    before = call(me, "inbox")
    assert [m["id"] for m in before] == [direct, shared]
    assert history(me) == [sent, direct, shared, mine, outgoing]
    assert history("nova | ONE") == [sent, direct, shared, mine, outgoing]
    assert history(sibling) == [shared, stolen, sibling_direct, sibling_sent]
    assert history(claimer) == [outgoing]
    assert outgoing not in history(peer)
    assert stolen in history(peer)

    assert history(me, "--with", peer) == [sent, direct, shared, mine]
    assert history(me, "--with", "VEGA|A") == [sent, direct, shared, mine]
    assert history(me, "--with", "Vega") == [outgoing]
    assert history(me, "--with", claimer) == [outgoing]
    assert history(me, "--with", "vega | B") == [outgoing]
    assert history(me, "--with", sibling) == []
    assert call(me, "inbox") == before
    call(me, "ack", str(direct))
    assert direct in history(me)

    # Pages hold the newest matches, displayed oldest-first.
    writer, reader = "Pager | writer", "Pager | reader"
    old = queue(writer, "Archive | old", "Older than one page")
    with ThreadPoolExecutor(4) as pool:
        ids = sorted(pool.map(lambda i: queue(writer, reader, str(i)), range(25)))
    assert history(reader) == ids[-20:]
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
    print("Inbox, routing, replies, claims, concurrent sends, sessions, history and compact passed")
