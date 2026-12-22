"""Exercise the CLI across independent processes without touching live mail."""
import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCRIPT = Path(__file__).parent / "modelogue/scripts/board.py"


def call(me, *args, ok=True):
    result = subprocess.run(
        [sys.executable, SCRIPT, "--me", me, *args],
        env=dict(os.environ, HOME=home, USERPROFILE=home),
        capture_output=True, text=True,
    )
    assert result.returncode == (0 if ok else 2), result
    return json.loads(result.stdout) if ok else result.stderr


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
    print("Inbox, routing, replies, claims and concurrent sends passed")
