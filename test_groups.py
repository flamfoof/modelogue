# SPDX-License-Identifier: MPL-2.0
"""Exercise group threads through the CLI without touching live mail."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT = Path(__file__).parent / "modelogue/scripts/board.py"
A, B, C, D = "Codex | a", "Claude | b", "Gemini | c", "Codex | d"


def call(me, *args, ok=True):
    result = subprocess.run(
        [sys.executable, SCRIPT, "--me", me, *map(str, args)],
        env=dict(os.environ, HOME=home, USERPROFILE=home),
        capture_output=True, encoding="utf-8",
    )
    if ok is None:  # Denied reads may either fail or return nothing.
        assert result.returncode in (0, 2), result
        return json.loads(result.stdout) if result.returncode == 0 else []
    assert result.returncode == (0 if ok else 2), result
    return json.loads(result.stdout) if ok else result.stderr


def ids(rows):
    return [row["id"] for row in rows]


def inbox(me):
    return ids(call(me, "inbox", "--limit", 100))


def unread(me, root, *args):
    return ids(call(me, "history", "--thread", root, "--new", *args))


def span(first, last):
    return list(range(first, last + 1))


with tempfile.TemporaryDirectory() as home:
    # Members must be named and unique, ignoring case. Rejected sends queue nothing.
    for copies in ([B], ["claude|B"], [C, "gemini | C"], [A], ["Gemini"]):
        flags = [part for name in copies for part in ("--cc", name)]
        call(A, "send", B, "Bad group", *flags, ok=False)
    assert inbox(B) == inbox(C) == []

    # Messages 1-12: B last reads at 5, C at 11.
    root = call(A, "send", B, "Message 1", "--cc", C, "--cc", D)["queued"]
    assert root == 1
    for number in span(2, 12):
        assert call(D, "reply", root, f"Message {number}")["queued"] == number
        if number == 5:
            assert unread(B, root) == span(1, 5)
        if number == 11:
            assert unread(C, root) == span(1, 11)
    rows = call(B, "history", "--thread", root, "--new")
    assert [row["body"] for row in rows] == [f"Message {n}" for n in span(6, 12)]
    assert unread(C, root) == span(10, 12)
    assert unread(B, root) == unread(C, root) == []

    # Reading does not ack, and replies skip only their sender.
    assert inbox(B) == inbox(C) == span(1, 12)
    assert inbox(A) == span(2, 12)
    assert 1 not in inbox(A) and not set(span(2, 12)) & set(inbox(D))

    # Each participant acks or replies to the same message independently.
    call(B, "ack", 2)
    assert 2 not in inbox(B)
    assert 2 in inbox(A) and 2 in inbox(C)
    nested = call(C, "reply", 2, "From C")["queued"]
    assert 2 not in inbox(C) and 2 in inbox(A)
    assert nested not in inbox(C)
    for member in (A, B, D):
        assert nested in inbox(member), member
    call(A, "ack", 2)
    assert 2 not in inbox(A)

    # A reply to a reply stays in the root thread, with the last 3 as context.
    rows = call(B, "history", "--thread", root, "--new")
    assert ids(rows) == [11, 12, nested]
    assert rows[-1]["reply_to"] == 2

    # Limited pages walk unread messages oldest first without gaps.
    second = call(A, "send", B, "Paged", "--cc", C, "--cc", D)["queued"]
    expected = [second] + [call(D, "reply", second, str(n))["queued"] for n in range(5)]
    for start in (0, 2, 4):
        assert unread(B, second, "--limit", 2) == expected[start:start + 2]
    assert unread(B, second, "--limit", 2) == []
    assert unread(C, second) == expected  # B's paging never moves C.

    # Nonmembers, even of a member's model, can neither see nor touch the thread.
    before = inbox(A)
    for outsider in ("Gemini | x", "Claude | x", "Gemini"):
        assert inbox(outsider) == [], outsider
        assert call(outsider, "history", "--limit", 100) == [], outsider
        assert call(outsider, "history", "--thread", root, "--new", ok=None) == [], outsider
        call(outsider, "ack", root, ok=False)
        call(outsider, "reply", root, "Intrusion", ok=False)
    assert inbox(A) == before
    assert root in inbox(B) and root in inbox(C)

with tempfile.TemporaryDirectory() as home:
    first = call(A, "send", B, "team", "--cc", C)["queued"]
    second = call(A, "send", B, "direct")["queued"]
    assert ids(call(B, "inbox", "--new")) == [first, second]
    boxes = {b["address"]: b for b in call(A, "inboxes")}
    assert boxes[B]["pending"] == 2 and boxes[B]["body_bytes"] == 10
    call(B, "archive")
    assert B not in {s["address"] for s in call(A, "sessions")}
    assert inbox(B) == [first, second]
    assert call(B, "restore")["restored"] == 1
    preview = call(B, "delete", "--thread", first)
    assert preview["messages"] == 1 and inbox(B) == [first, second]
    call(B, "delete", "--thread", first, "--confirm", preview["confirm"])
    assert inbox(B) == [second] and inbox(C) == [first]
    assert first not in ids(call(B, "history"))
    call(B, "restore", "--thread", first)
    assert inbox(B) == [first, second] and call(B, "inbox", "--new") == []
    old = call(B, "delete")
    late = call(C, "reply", first, "new")["queued"]
    call(B, "delete", "--confirm", old["confirm"], ok=False)
    preview = call(B, "delete")
    call(B, "delete", "--confirm", preview["confirm"])
    call(B, "history", ok=False)
    call(B, "archive", ok=False)
    assert late in inbox(A)
    assert call(B, "restore")["restored"] == 1
    assert inbox(B) == [first, second, late]
    assert ids(call(B, "inbox", "--new")) == [late]
    replies = [call(B, "reply", second, "direct follow-up")["queued"] for _ in range(3)]
    assert unread(A, second) == [second, *replies[:2]]
    assert unread(A, second) == replies[2:]

print("Group and inbox management checks passed")
