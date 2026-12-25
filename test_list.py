# SPDX-License-Identifier: MPL-2.0
"""Check the readable list of sessions and models. No model runs."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "modelogue/scripts/board.py"


class ListTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        # Nothing listens on port 9, and no client is on PATH.
        self.environment = dict(os.environ, HOME=folder.name, USERPROFILE=folder.name, CLAUDE_CONFIG_DIR=folder.name,
                                CODEX_HOME=folder.name, OLLAMA_HOST="127.0.0.1:9", PATH="")

    def board(self, *args, code=0):
        result = subprocess.run([sys.executable, SCRIPT, *args], env=self.environment, capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stderr if code else result.stdout

    def models(self):
        (self.home / "models_cache.json").write_text(json.dumps(dict(fetched_at="2026-01-01T00:00:00Z", models=[
            dict(slug="big", visibility="list", supported_reasoning_levels=[dict(effort="low"), dict(effort="high")]),
            dict(slug="small", visibility="list", supported_reasoning_levels=[])])))
        (self.home / "config.toml").write_text('model = "big"\n')
        catalog = self.home / "cache/model-catalog"
        catalog.mkdir(parents=True)
        (catalog / "a.json").write_text(json.dumps(dict(fetchedAt=time.time() * 1000, catalog=dict(
            surface="cc", state=dict(model="opus-x"), config=dict(models=[dict(id="opus-x"), dict(id="haiku-x")])))))

    def test_all_shows_sessions_and_models_of_each_client(self):
        self.models()
        for me in ("Claude | one", "claude | two", "Codex | three", "OpenCode | four"):
            self.board("--me", me, "inbox")
        self.board("--me", "Claude | gone", "leave")
        self.board("--me", "Claude | hidden", "inbox")
        self.board("--me", "Claude | hidden", "archive")
        shown = self.board("list")
        self.assertEqual(shown, self.board("list", "all"))
        claude, codex, other = (shown[shown.index(name):] for name in ("\nClaude\n", "\nCodex\n", "\nOpenCode\n"))
        claude, codex = claude[:claude.index("\nCodex\n")], codex[:codex.index("\nOpenCode\n")]
        for text in ("Claude | one", "claude | two", "just now", "Claude | gone", "offline", "opus-x (current)", "haiku-x"):
            self.assertIn(text, claude)
        self.assertNotIn("hidden", shown)
        self.assertIn("Codex | three", codex)
        # Python 3.10 cannot read Codex's TOML settings.
        self.assertIn("big (current)" if sys.version_info >= (3, 11) else "    big\n", codex)
        self.assertIn("small", codex)
        self.assertIn("OpenCode | four", other)
        self.assertIn("not available", other)
        self.assertNotIn("Ollama", shown)

    def test_one_client_whatever_the_case(self):
        self.models()
        self.board("--me", "Claude | one", "inbox")
        self.board("--me", "Codex | three", "inbox")
        shown = self.board("list", "CLAUDE")
        self.assertIn("Claude | one", shown)
        self.assertNotIn("Codex", shown)
        # A client can have models but no session yet, or the other way around.
        self.assertIn("none in this inbox yet", self.board("--scope", "directory", "list", "codex"))
        self.assertIn("ollama serve", self.board("list", "ollama"))

    def test_listing_changes_nothing(self):
        self.board("--me", "Claude | me", "list")
        self.assertFalse((self.home / ".modelogue").exists())

    def test_an_unknown_client_is_explained(self):
        self.board("--me", "OpenCode | four", "inbox")
        self.assertIn("OpenCode", self.board("list", "nobody", code=2))

    def test_other_commands_still_need_an_address(self):
        self.assertIn("--me", self.board("inbox", code=2))


if __name__ == "__main__":
    unittest.main()
