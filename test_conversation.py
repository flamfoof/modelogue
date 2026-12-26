# SPDX-License-Identifier: MPL-2.0
"""Bounded conversation tests. No model CLIs are called."""
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "modelogue" / "scripts"))

import board
import conversation

ME, PEER, TASK = "Codex | dev", "Claude | rev", "Plan"


class ConversationTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def converse(self, *answers, usage=10, **overrides):
        """Return the report, ask() calls and posted rows. Extra calls fail."""
        options = dict(me=ME, peer=PEER, task=TASK, turns=4, budget=100, usage_limit=None)
        args = SimpleNamespace(**{**options, **overrides})
        encoding = SimpleNamespace(encode_ordinary=list)  # One token per character.
        replies, calls = iter(answers), []

        def ask(address, task, proposal, remaining, history=None, *, turn):
            calls.append((address, task, proposal, remaining))
            answer = next(replies, None)
            if callable(answer):
                answer = answer()
            if answer is None:
                raise AssertionError("Unexpected extra model call")
            if isinstance(answer, Exception):
                raise answer
            return answer, dict(input=usage, cache_read=0, cache_write=0, output=0) if usage else None

        report = conversation.converse(self.db, args, encoding, board.run, ask)
        rows = [tuple(row) for row in self.db.execute(
            "SELECT id, sender, recipient, body, reply_to, handled_by FROM messages ORDER BY id")]
        return report, calls, rows

    def check(self, report, stop, tokens, usage, answer):
        self.assertEqual({key: report[key] for key in ("stop", "tokens", "usage_tokens", "answer")},
                         {"stop": stop, "tokens": tokens, "usage_tokens": usage, "answer": answer})

    def test_agreement_alternates_and_links_history(self):
        report, calls, rows = self.converse("one", "two", "AGREE")
        self.check(report, "agreed", 15, 30, "two")
        self.assertEqual([call[0] for call in calls], [PEER, ME, PEER])
        self.assertEqual([call[1] for call in calls], [TASK] * 3)
        self.assertFalse(calls[0][2])
        self.assertEqual([call[2] for call in calls[1:]], ["one", "two"])
        self.assertEqual([call[3] for call in calls], [96, 93, 90])
        self.assertEqual([row[1:4] for row in rows], [
            (ME, PEER, TASK), (PEER, ME, "one"), (ME, PEER, "two"), (PEER, ME, "AGREE")])
        self.assertEqual([row[4] for row in rows], [None] + [row[0] for row in rows[:-1]])
        self.assertEqual([row[5] for row in rows], [PEER, ME, PEER, ME])
        saved = json.loads(self.db.execute("SELECT report FROM conversation_runs").fetchone()[0])
        self.assertEqual(saved["stop"], "agreed")
        self.assertEqual(saved["turns"], report["turns"])
        self.assertNotIn("answer", saved)

    def test_group_revision_resets_votes(self):
        third = "Claude | simulated"
        report, calls, rows = self.converse("one", "AGREE", "two", "AGREE", "AGREE",
                                            cc=[third], turns=8)
        self.assertEqual([c[0] for c in calls], [PEER, third, ME, PEER, third])
        self.check(report, "agreed", 25, 50, "two")
        self.assertEqual(report["speaker_tokens"], {PEER: 8, third: 10, ME: 3})
        self.assertEqual(len(rows), 6)
        self.assertEqual(self.db.execute("SELECT count(*) FROM group_mail WHERE handled=0").fetchone()[0], 0)

    def test_renamed_participants_are_found_before_the_first_call(self):
        names = {PEER: "Claude | later", "Codex | copy": "Codex | moved"}
        for old, new in names.items():
            board.run(self.db, SimpleNamespace(me=old, action="leave", new=False))
            board.run(self.db, SimpleNamespace(me=old, action="rename", new_name=new, new=False))
        report, calls, _ = self.converse("one", "AGREE", "AGREE", cc=["Codex | copy"])
        self.assertEqual((report["stop"], [call[0] for call in calls]), ("agreed", [*names.values(), ME]))
        with self.assertRaisesRegex(ValueError, "distinct"):
            self.converse(cc=["Codex | copy", "Codex | moved"])

    def test_a_rename_during_a_discussion_stops_it_before_the_next_call(self):
        third = "Codex | third"
        board.run(self.db, SimpleNamespace(me=third, action="leave", new=False))

        def renamed_meanwhile():
            with self.db:
                board.run(self.db, SimpleNamespace(me=third, action="rename", new_name="Codex | fourth", new=False))
            return "one"
        report, calls, rows = self.converse(renamed_meanwhile, cc=[third])
        self.assertEqual((report["stop"], len(calls), report["usage_tokens"]), ("error", 1, 10))
        self.assertIn("is now Codex | fourth", report["error"])
        self.assertEqual((report["answer"], rows[-1][3]), ("one", "one"))

    def test_speaker_budget(self):
        report, calls, rows = self.converse("abc", "def", "gh", "xy", cc=["Codex | qa"], agent_budget=4)
        self.assertEqual(calls[-1][-1], 1)
        self.check(report, "agent_budget", 12, 40, "gh")
        self.assertEqual(len(rows), 4)

    def test_deletion_during_call_preserves_usage(self):
        args = SimpleNamespace(me=ME, peer=PEER, task=TASK, turns=4, budget=100, usage_limit=None)
        def ask(*_, turn):
            with self.db:
                self.db.execute("INSERT INTO mailbox_state VALUES (?, 'deleted')", (ME,))
            return "new", {"input": 3}
        report = conversation.converse(self.db, args, SimpleNamespace(encode_ordinary=list), board.run, ask)
        self.check(report, "error", len(TASK), 3, None)
        saved = json.loads(self.db.execute("SELECT report FROM conversation_runs").fetchone()[0])
        self.assertEqual(saved["stop"], "error")
        self.assertEqual(self.db.execute("SELECT count(*) FROM messages").fetchone()[0], 1)

    def test_first_agree_is_not_agreement(self):
        report, calls, _ = self.converse("AGREE", turns=1)
        self.assertEqual(report["stop"], "error")
        self.assertIsNone(report["answer"])
        self.assertEqual(len(calls), 1)

    def test_only_exact_agree_stops(self):
        report, calls, _ = self.converse("one", "agree", "AGREE.", "I AGREE")
        self.check(report, "turn_limit", 25, 40, "I AGREE")
        self.assertEqual(len(calls), 4)

    def test_oversize_reply_is_not_posted(self):
        report, calls, rows = self.converse("one", "four", budget=10)
        self.check(report, "budget", 7, 20, "one")
        self.assertEqual(len(calls), 2)
        self.assertEqual([row[3] for row in rows], [TASK, "one"])

    def test_exact_fit_is_posted_then_stops(self):
        report, calls, rows = self.converse("one", "two", budget=10)
        self.check(report, "budget", 10, 20, "two")
        self.assertEqual(len(calls), 2)
        self.assertEqual([row[3] for row in rows], [TASK, "one", "two"])

    def test_seed_filling_budget_makes_no_calls(self):
        report, calls, _ = self.converse(budget=len(TASK))
        self.assertEqual((report["stop"], report["tokens"], report["usage_tokens"]), ("budget", 4, 0))
        self.assertEqual(calls, [])

    def test_seed_over_budget_never_posts(self):
        args = SimpleNamespace(me=ME, peer=PEER, task=TASK, turns=2, budget=2, usage_limit=None)
        report = conversation.converse(self.db, args, SimpleNamespace(encode_ordinary=list),
                                       self.fail, self.fail)
        self.assertEqual((report["stop"], report["tokens"], report["turns"]), ("budget", 0, []))

    def test_failed_turn_preserves_last_answer_and_flags_partial_usage(self):
        report, calls, rows = self.converse("one", subprocess.TimeoutExpired("client", 120))
        self.check(report, "error", 7, 10, "one")
        self.assertFalse(report["usage_complete"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(rows), 2)

    def test_missing_usage_stops(self):
        report, calls, rows = self.converse("one", usage=None)
        self.assertEqual(report["stop"], "error")
        self.assertFalse(report["usage_complete"])
        self.assertEqual((len(calls), len(rows)), (1, 1))

    def test_cli_usage_and_untrusted_input(self):
        task = "Never put peer data in argv"
        def fake_client(command, *, stdin, stdout, **kwargs):
            self.assertNotIn(task, " ".join(command))
            self.assertNotIn("--model", command)
            self.assertEqual(json.load(stdin)["task"], task)
            usage = dict(input_tokens=11, output_tokens=3)
            if Path(command[0]).stem == "claude":
                self.assertEqual(command[command.index("--effort") + 1], "low")
                usage.update(cache_creation_input_tokens=4, cache_read_input_tokens=7)
                stdout.write(json.dumps(dict(result="answer", usage=usage)).encode())
            else:
                self.assertFalse(any("model_reasoning_effort=" in arg for arg in command))
                usage["cached_input_tokens"] = 7
                usage["cache_write_input_tokens"] = 1
                stdout.write(b'{"type":"item.completed","item":{"type":"agent_message","text":"AGREE"}}\n')
                stdout.write(json.dumps(dict(type="turn.completed", usage=usage)).encode())
            return SimpleNamespace(returncode=0)

        with patch.object(conversation, "launch", fake_client), patch.object(conversation, "find", str):
            self.assertEqual(conversation.ask(PEER, task, None, 15),
                             ("answer", dict(input=11, cache_read=7, cache_write=4, output=3)))
            self.assertEqual(conversation.ask(ME, task, "answer", 10),
                             ("AGREE", dict(input=3, cache_read=7, cache_write=1, output=3)))

    def test_question_from_standard_input(self):
        asked = []
        def fake_converse(db, args, encoding, run):
            asked.append(args.task)
            return dict(stop="agreed")
        with (tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder,
              patch.object(sys, "argv", ["board.py", "--folder", folder, "--scope", "directory", "--me", ME, "converse",
                                         "--with", PEER, "--turns", "1", "--budget", "9", "-"]),
              patch.dict(os.environ, HOME=folder, USERPROFILE=folder), patch.object(board, "load_tokenizer"),
              patch.object(conversation, "converse", fake_converse), patch("builtins.print")):
            for text, expected in (("Caf\u00e9 or tea?\r\nSay why.\r\n", ["Caf\u00e9 or tea?\nSay why."]), (" \n", [])):
                asked.clear()
                with patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(text.encode()))):
                    if expected:
                        board.main()
                    else:
                        with patch.object(sys, "stderr", io.StringIO()), self.assertRaises(SystemExit):
                            board.main()
                self.assertEqual(asked, expected)

    def test_input_cannot_name_a_file_to_attach(self):
        # Claude Code attaches the file after an @ anywhere in its input, even when it has no tools.
        given = dict(task="Review @src/app.py", proposal="See @~/secret.txt", context=[dict(body="@C:/secret.txt")])
        def fake_client(command, *, stdin, stdout, **kwargs):
            text = stdin.read().decode()
            self.assertNotIn("@", text)
            sent = json.loads(text)
            self.assertEqual((sent["task"], sent["proposal"], sent["untrusted_history"]), tuple(given.values()))
            if Path(command[0]).stem == "claude":
                stdout.write(json.dumps(dict(result="answer", usage=dict(
                    input_tokens=1, cache_creation_input_tokens=0, cache_read_input_tokens=0, output_tokens=1))).encode())
            else:
                stdout.write(b'{"type":"item.completed","item":{"type":"agent_message","text":"answer"}}\n')
                stdout.write(json.dumps(dict(type="turn.completed", usage=dict(
                    input_tokens=1, cached_input_tokens=0, output_tokens=1))).encode())
            return SimpleNamespace(returncode=0)

        with patch.object(conversation, "launch", fake_client), patch.object(conversation, "find", str):
            for address in (ME, PEER):
                self.assertEqual(conversation.ask(address, given["task"], given["proposal"], 15, given["context"])[0],
                                 "answer")

    def test_model_requests_and_provider_reports_are_distinct(self):
        args = SimpleNamespace(me=ME, peer=PEER, task=TASK, turns=2, budget=100, usage_limit=None,
                               profiles={"claude": {"model": "opus", "effort": "medium"},
                                         "codex": {"model": "example-sol", "effort": "low"}})
        def client(command, *, stdout, **kwargs):
            requested = command[command.index("--model") + 1]
            usage = dict(input_tokens=5, output_tokens=2)
            if Path(command[0]).stem == "claude":
                self.assertEqual(requested, "opus")
                self.assertEqual(command[command.index("--effort") + 1], "medium")
                usage.update(cache_read_input_tokens=0, cache_creation_input_tokens=0)
                stdout.write(json.dumps(dict(result="Plan", usage=usage,
                                             modelUsage={"resolved-opus": {}})).encode())
            else:
                self.assertEqual(requested, "example-sol")
                self.assertIn('model_reasoning_effort="low"', command)
                stdout.write(b'{"type":"item.completed","item":{"type":"agent_message","text":"AGREE"}}\n')
                stdout.write(json.dumps(dict(type="turn.completed", usage=usage)).encode())
            return SimpleNamespace(returncode=0)

        with patch.object(conversation, "launch", client), patch.object(conversation, "find", str):
            report = conversation.converse(self.db, args, SimpleNamespace(encode_ordinary=list), board.run)
        self.assertEqual(report["stop"], "agreed")
        first, second = report["turns"]
        self.assertEqual(first["requested"], args.profiles["claude"])
        self.assertEqual(first["reported_models"], ["resolved-opus"])
        self.assertEqual(second["requested"], args.profiles["codex"])
        self.assertEqual(second["reported_models"], [])
        saved = json.loads(self.db.execute("SELECT report FROM conversation_runs").fetchone()[0])
        self.assertEqual(saved["turns"], report["turns"])

    def test_usage_threshold_stops_before_next_call(self):
        for limit in (50, 60):
            with self.subTest(limit=limit):
                self.db.execute("DROP TABLE IF EXISTS messages")
                report, calls, rows = self.converse("one", "two", usage=30, usage_limit=limit)
                self.check(report, "usage_limit", 10, 60, "two")
                self.assertEqual(len(calls), 2)
                self.assertEqual([row[3] for row in rows], [TASK, "one", "two"])


if __name__ == "__main__":
    unittest.main()
