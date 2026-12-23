# SPDX-License-Identifier: MPL-2.0
"""Check that mail follows a session to its new name. Everything runs on a disposable board."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent / "modelogue/scripts"
sys.path.insert(0, str(SCRIPTS))

import alerts
import mailboxes
import mcp_server
from adapter import Adapter

OLD, NEW, PEER, THIRD = "Claude | old", "Claude | new", "Codex | peer", "Codex | third"


class RenameTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        environment = patch.dict(os.environ, HOME=str(self.root), USERPROFILE=str(self.root))
        environment.start()
        self.addCleanup(environment.stop)
        self.board = self.root / ".modelogue"

    def cli(self, me, *args, code=0):
        result = subprocess.run([sys.executable, SCRIPTS / "board.py", "--me", me, *map(str, args)], cwd=self.root,
                                capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, code, result.stderr)
        return json.loads(result.stdout) if not code else result.stderr

    def bodies(self, me, *args):
        return [row["body"] for row in self.cli(me, *(args or ("inbox",)))]

    def test_a_blocked_inbox_mentions_the_sandbox(self):
        (self.board / "board.sqlite3").mkdir(parents=True)
        error = self.cli(OLD, "inbox", code=2)
        self.assertIn("sandbox", error)
        self.assertIn("guided_setup.py", error)

    def test_unread_mail_moves_and_can_be_answered(self):
        self.cli(PEER, "send", OLD, "handled")
        self.cli(OLD, "ack", 1)
        self.cli(PEER, "send", OLD, "waiting")
        self.assertEqual(self.cli(OLD, "rename", NEW)["moved"], 1)
        self.assertEqual(self.bodies(NEW), ["waiting"])
        self.assertEqual(self.cli(NEW, "reply", 2, "answer")["to"], PEER)
        # Handled mail stays readable under the old name.
        self.assertEqual(self.bodies(OLD, "history"), ["handled"])

    def test_later_mail_to_the_old_name_is_forwarded(self):
        self.cli(OLD, "send", PEER, "question")
        self.cli(OLD, "rename", NEW)
        sent = self.cli(PEER, "send", OLD.upper(), "direct")
        self.assertEqual(sent["to"], NEW)
        self.assertIn(f"is now {NEW}", sent["note"])
        self.assertEqual(self.cli(PEER, "reply", 1, "answer")["to"], NEW)
        self.assertEqual(self.bodies(NEW), ["direct", "answer"])

    def test_group_mail_follows(self):
        thread = self.cli(PEER, "send", OLD, "start", "--cc", THIRD)["thread"]
        self.cli(OLD, "rename", NEW)
        self.assertEqual(self.bodies(NEW), ["start"])
        self.assertIn(NEW, self.cli(THIRD, "reply", thread, "from third")["to"])
        self.assertEqual(self.bodies(NEW), ["start", "from third"])
        self.cli(NEW, "reply", thread, "from new")
        self.assertIn("from new", self.bodies(PEER))
        # Naming both forms must not deliver two copies.
        both = self.cli(PEER, "send", OLD, "again", "--cc", NEW)
        self.assertEqual(sorted(both["to"]), sorted([PEER, NEW]))

    def test_the_old_name_is_refused_instead_of_looking_empty(self):
        self.cli(OLD, "sessions")
        self.cli(OLD, "rename", NEW)
        for command in (["inbox"], ["send", PEER, "x"], ["ack", 1], ["alerts", "on"], ["inbox", "--wait", 1]):
            self.assertIn(f"now {NEW}", self.cli(OLD, *command, code=2))
        self.assertNotIn(OLD, [row["address"] for row in self.cli(NEW, "sessions")])

    def test_an_mcp_server_with_the_old_name_follows(self):
        """Its name is fixed in the client's settings, which may serve other projects too."""
        server = Adapter(OLD, folder=self.board)
        self.cli(PEER, "send", OLD, "before")
        self.assertEqual(server.inbox(new=True)["messages"][0]["body"], "before")
        self.cli(OLD, "rename", NEW)
        self.cli(PEER, "send", NEW, "after")
        for chat in (server, Adapter(OLD, folder=self.board)):
            self.assertEqual([row["body"] for row in chat.inbox()["messages"]], ["before", "after"])
        self.assertEqual(server.send(PEER, "question")["from"], NEW)
        self.assertEqual(server.reply(1, "answer")["from"], NEW)
        self.assertEqual(server.models()["address"], NEW)
        self.cli(NEW, "rename", OLD)
        self.assertEqual(server.send(PEER, "again")["from"], OLD)

    def test_a_new_mcp_server_introduces_itself_with_the_current_name(self):
        self.cli(OLD, "sessions")
        self.cli(OLD, "rename", NEW)
        self.assertIn(f"You are {NEW}", mcp_server.instructions(Adapter(OLD, folder=self.board).me, None, None))

    def test_model_settings_follow(self):
        self.cli(OLD, "models", "--profile", "performance")
        self.cli(OLD, "sessions")
        self.cli(OLD, "rename", NEW)
        self.assertEqual(self.cli(NEW, "models")["effort"], "high")
        # The latest choice comes along when the rename is undone.
        self.cli(NEW, "models", "--profile", "economy")
        self.cli(NEW, "rename", OLD)
        self.assertEqual(self.cli(OLD, "models")["effort"], "low")

    def test_model_settings_already_made_for_the_new_name_win(self):
        self.cli(OLD, "models", "--profile", "performance")
        self.cli(NEW, "models", "--profile", "economy")
        self.cli(OLD, "sessions")
        self.cli(OLD, "rename", NEW)
        self.assertEqual(self.cli(NEW, "models")["effort"], "low")

    def test_model_settings_of_the_old_name_are_refused(self):
        self.cli(OLD, "sessions")
        self.cli(OLD, "rename", NEW)
        self.assertIn("is now", self.cli(OLD, "models", "--profile", "performance", code=2))

    def test_unreadable_model_settings_do_not_hide_a_finished_rename(self):
        self.cli(OLD, "sessions")
        (self.board / "models.json").write_text("{")
        result = self.cli(OLD, "rename", NEW)
        self.assertEqual(result["address"], NEW)
        self.assertIn("models.json", result["models"])

    def test_moved_mail_is_new_for_a_name_that_was_tried_before(self):
        self.cli(PEER, "send", OLD, "waiting")
        self.cli(PEER, "send", "Claude", "for any Claude chat")
        self.cli(NEW, "inbox", "--new")
        self.cli(NEW, "history", "--with", PEER, "--new")
        self.cli(OLD, "rename", NEW)
        self.assertIn("waiting", self.bodies(NEW, "history", "--with", PEER, "--new"))
        self.assertIn("waiting", self.bodies(NEW, "inbox", "--new"))

    def test_a_rename_during_a_call_is_followed(self):
        self.cli(OLD, "sessions")
        server, names = Adapter(OLD, folder=self.board), []
        current = mailboxes.current

        def late(db, name):
            result = current(db, name)
            if not names:
                names.append(self.cli(OLD, "rename", NEW))
            return result
        with patch.object(mailboxes, "current", late):
            self.assertEqual(server.send(PEER, "question")["from"], NEW)
        self.assertEqual(self.bodies(PEER), ["question"])

    def test_a_board_that_cannot_be_read_does_not_stop_the_server_from_starting(self):
        self.board.mkdir()
        (self.board / "board.sqlite3").write_bytes(b"not a database" * 100)
        self.assertEqual(Adapter(OLD, folder=self.board).me, OLD)
        self.assertEqual(Adapter(OLD, folder=self.board).models()["address"], OLD)

    def test_renaming_back_undoes_it(self):
        self.cli(PEER, "send", OLD, "before")
        self.cli(OLD, "rename", NEW)
        self.cli(PEER, "send", NEW, "between")
        self.cli(NEW, "rename", OLD)
        self.assertEqual(self.bodies(OLD), ["before", "between"])
        self.assertEqual(self.cli(PEER, "send", NEW, "after")["to"], OLD)
        self.assertIn(OLD, [row["address"] for row in self.cli(PEER, "sessions")])
        self.cli(OLD, "rename", NEW)
        self.assertEqual(self.bodies(NEW), ["before", "between", "after"])

    def test_two_renames_in_a_row(self):
        self.cli(OLD, "sessions")
        self.cli(OLD, "rename", NEW)
        self.cli(NEW, "rename", "Claude | newest")
        self.assertEqual(self.cli(PEER, "send", OLD, "x")["to"], "Claude | newest")
        self.assertIn("now Claude | newest", self.cli(OLD, "inbox", code=2))
        # Going back to the first name must not create a circle.
        self.cli("Claude | newest", "rename", OLD)
        for name in (OLD, NEW, "Claude | newest"):
            self.assertEqual(self.cli(PEER, "send", name, "y")["to"], OLD)

    def test_unsuitable_names_are_refused(self):
        self.cli(PEER, "send", OLD, "mine")
        self.cli(PEER, "send", "Claude | busy", "theirs")
        self.cli("Claude | writer", "send", PEER, "theirs")
        for name in ("Codex | new", "Claude", OLD, OLD.upper(), "Claude | busy", "Claude | writer"):
            self.cli(OLD, "rename", name, code=2)
        self.cli("Claude", "rename", NEW, code=2)
        self.assertIn("Unknown", self.cli("Claude | nobody", "rename", NEW, code=2))
        self.assertEqual(self.bodies(OLD), ["mine"])

    def test_a_name_that_only_looked_around_can_be_taken(self):
        self.cli(PEER, "send", OLD, "mine")
        self.cli(NEW, "inbox")
        self.cli(OLD, "rename", NEW)
        self.assertEqual(self.bodies(NEW), ["mine"])

    def test_a_forwarded_name_cannot_be_taken_by_another_session(self):
        self.cli(OLD, "sessions")
        self.cli(OLD, "rename", NEW)
        self.cli("Claude | other", "sessions")
        self.cli("Claude | other", "rename", OLD, code=2)

    def test_a_middle_name_cannot_be_taken_in_another_letter_case(self):
        self.cli(PEER, "send", OLD, "x")
        self.cli(OLD, "rename", NEW)
        self.cli(NEW, "rename", "Claude | newest")
        self.cli("Claude | other", "sessions")
        self.cli("Claude | other", "rename", NEW.replace("new", "NEW"), code=2)
        self.assertEqual(self.cli(PEER, "send", OLD, "y")["to"], "Claude | newest")

    def test_a_rename_waits_for_a_send_that_was_already_checked(self):
        self.cli(OLD, "sessions")
        check, others = mailboxes.check_renamed, []

        def pause(db, me):
            check(db, me)
            if not others:
                others.append(threading.Thread(target=self.cli, args=(OLD, "rename", NEW)))
                others[0].start()
                others[0].join(1.5)
                self.assertTrue(others[0].is_alive(), "renamed between the check and the send")
        with patch.object(mailboxes, "check_renamed", pause):
            Adapter(OLD, folder=self.board).send(PEER, "in time")
        others[0].join(10)
        self.assertEqual(self.cli(PEER, "reply", 1, "answer")["to"], NEW)

    def test_the_old_name_cannot_be_restored(self):
        self.cli(OLD, "sessions")
        self.cli(OLD, "rename", NEW)
        for command in ("restore", "archive", "delete"):
            self.assertIn("is now", self.cli(OLD, command, code=2))
        self.assertNotIn(OLD, [row["address"] for row in self.cli(NEW, "sessions")])

    def test_a_group_of_ones_own_names_is_refused(self):
        self.cli(OLD, "sessions")
        self.cli(OLD, "rename", NEW)
        self.cli(NEW, "rename", "Claude | newest")
        self.cli("Claude | newest", "send", OLD, "to myself", "--cc", NEW, code=2)

    def test_hidden_mail_stays_hidden(self):
        self.cli(PEER, "send", OLD, "hide me")
        code = self.cli(OLD, "delete", "--thread", 1)["confirm"]
        self.cli(OLD, "delete", "--thread", 1, "--confirm", code)
        self.assertEqual(self.cli(OLD, "rename", NEW)["moved"], 0)
        self.assertEqual(self.bodies(NEW), [])

    def test_alerts_do_not_move(self):
        self.cli(OLD, "sessions")
        with patch.dict(os.environ, CLAUDE_CODE_MESSAGING_SOCKET="s", CLAUDE_CODE_MESSAGING_TOKEN="t"):
            alerts.turn_on(self.board, OLD)
        self.assertIn("alerts", self.cli(OLD, "rename", NEW)["note"])
        for name in (OLD, NEW):
            self.assertEqual(alerts.status(self.board, name)["alerts"], "off")


if __name__ == "__main__":
    unittest.main()
