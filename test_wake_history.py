# SPDX-License-Identifier: MPL-2.0
"""Repeated wake deliveries must not leave saved chats behind.

Runs the documented Claude command with the installed client against a local stand-in for the API.
Mail and client settings are disposable, and no model is called."""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BOARD = ROOT / "modelogue/scripts/board.py"
FLAG = "--no-session-persistence"


def recipe():
    """The Claude command after -- in the documented wake example."""
    line = re.search(r"^python .* wake .* -- (claude .*)$", (ROOT / "docs/messaging.md").read_text(encoding="utf-8"),
                     re.MULTILINE)
    return shlex.split(line[1])


class Api(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, kind, body):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        self.answer("application/json", b"{}")

    do_HEAD = do_GET

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        text = {"type": "text", "text": "ok"}
        message = {"id": "msg_test", "type": "message", "role": "assistant", "model": "test", "content": [text],
                   "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}
        if not request.get("stream"):
            return self.answer("application/json", json.dumps(message).encode())
        events = [
            {"type": "message_start", "message": {**message, "content": [], "stop_reason": None}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "ok"}},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}},
            {"type": "message_stop"}]
        self.answer("text/event-stream", "".join(
            f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode())


class WakeHistoryTest(unittest.TestCase):
    def test_documented_command_does_not_save_the_chat(self):
        self.assertIn(FLAG, recipe())
        skill = (ROOT / "modelogue/SKILL.md").read_text(encoding="utf-8")
        launch = next(line for line in skill.splitlines() if "`wake --from" in line)
        for flag in (FLAG, "--ephemeral"):
            self.assertIn(flag, launch)

    @unittest.skipUnless(shutil.which("claude"), "Claude Code is not installed")
    def test_repeated_deliveries_leave_no_chats(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Api)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        command = [part for part in recipe() if part != FLAG]
        # The first case shows that this test can see a saved chat.
        self.assertEqual(self.saved_chats(server, command), 2)
        self.assertEqual(self.saved_chats(server, [*command, FLAG]), 0)

    def saved_chats(self, server, command):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
            root = Path(temporary)
            for name in ("config", "work", "mail"):
                (root / name).mkdir()
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(("CLAUDE", "ANTHROPIC", "MODELOGUE"))}
            env.update(CLAUDE_CONFIG_DIR=str(root / "config"), ANTHROPIC_API_KEY="local-test",
                       ANTHROPIC_BASE_URL=f"http://127.0.0.1:{server.server_port}",
                       CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", HOME=str(root), USERPROFILE=str(root))

            def board(me, *args):
                result = subprocess.run(
                    [sys.executable, BOARD, "--folder", root / "mail", "--me", me, *args], env=env,
                    cwd=root / "work", stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", timeout=120)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                return result.stdout

            for number in range(2):
                board("Claude | lead", "send", "Claude | seat", f"Disposable message {number}")
                self.assertIn("ok", board("Claude | seat", "wake", "--from", "Claude | lead", "--wait", "5",
                                          "--", *command))
            return len(list((root / "config").glob("projects/**/*.jsonl")))


if __name__ == "__main__":
    unittest.main()
