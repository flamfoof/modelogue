# SPDX-License-Identifier: MPL-2.0
"""Check the shared adapter against the CLI on a disposable board. No model CLIs are called."""
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent / "modelogue/scripts"
sys.path.insert(0, str(SCRIPTS))

import board
from adapter import Adapter

for name in ("CLAUDECODE", "CODEX_THREAD_ID"):  # These would mark mail when an assistant runs the tests.
    os.environ.pop(name, None)

A, B, C = "Codex | a", "Claude | b", "Gemini | c"


def ids(page):
    return [row["id"] for row in page["messages"]]


class Disposable(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        self.folder = self.home / ".modelogue"

    def open(self, me, **options):
        return Adapter(me, folder=self.folder, **options)

    def cli(self, me, *args, **environment):
        result = subprocess.run([sys.executable, SCRIPTS / "board.py", "--me", me, *map(str, args)],
                                env=dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home), **environment),
                                capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)


class AdapterTest(Disposable):
    def test_direct_handoff_with_cli(self):
        a = self.open("codex|a")
        first = a.send(B, "--not a flag\n🐎")["queued"]
        self.assertEqual(self.cli(B, "inbox")[0]["body"], "--not a flag\n🐎")
        answer = self.cli(B, "reply", first, "Done")["queued"]
        page = a.inbox()
        self.assertEqual((ids(page), page["messages"][0]["reply_to"]), ([answer], first))
        self.assertNotIn("receipt", page)
        self.assertEqual(a.ack(answer)["handled_by"], "codex | a")
        self.assertEqual(ids(a.inbox()), [])
        self.assertEqual(ids(a.history(peer=B)), [first, answer])

    def test_a_wait_can_be_for_one_sender(self):
        lead, helper, me = "Claude | lead", "Claude | qa", "Claude | ui"
        self.cli(lead, "send", me, "--cc", helper, "the plan")
        self.assertEqual([row["body"] for row in self.cli(me, "inbox", "--new")], ["the plan"])
        self.cli(helper, "reply", "1", "done")
        # Others' mail does not end the wait, and mail that was already read does not come back.
        self.assertEqual(self.cli(me, "inbox", "--new", "--from", lead, "--wait", "1"), [])
        self.cli(lead, "reply", "2", "merged")
        self.assertEqual([row["body"] for row in self.cli(me, "inbox", "--new", "--from", "claude | LEAD")], ["merged"])
        self.assertEqual(self.cli(me, "inbox", "--new", "--from", lead), [])
        # The skipped message is not lost.
        self.assertIn("done", [row["body"] for row in self.cli(me, "inbox", "--new")])
        self.cli(lead, "rename", "Claude | boss")
        self.assertEqual(len(self.cli(me, "inbox", "--from", lead)), 2)

    def test_a_dash_reads_the_text_from_standard_input(self):
        tricky = "It's a \"test\" with $HOME, `ticks` and é.\n\n  Second line\n"

        def run(text, *args, code=0):
            result = subprocess.run([sys.executable, SCRIPTS / "board.py", "--me", A, *args], input=text, capture_output=True,
                                    env=dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)))
            self.assertEqual(result.returncode, code, result.stderr)
            return result

        run(tricky.encode(), "send", B, "-")
        run(b"\xef\xbb\xbf" + tricky.replace("\n", "\r\n").encode(), "send", B, "-")
        reader = self.open(B)
        bodies = [row["body"] for row in reader.inbox()["messages"]]
        self.assertEqual(bodies, [tricky.rstrip("\n")] * 2)
        reader.send(A, "question")
        run(tricky.encode(), "reply", "3", "-")
        for bad in (b"", b" \n", b"\xff\xfe"):
            run(bad, "send", B, "-", code=2)

    def test_inbox_reports_how_many_more_are_waiting(self):
        sender, reader = self.open(A), self.open(B)
        for number in range(5):
            sender.send(B, str(number))
        self.assertEqual(reader.inbox()["waiting"], 2)
        self.assertNotIn("waiting", reader.inbox(limit=5))
        page = reader.inbox(new=True)
        self.assertEqual(page["waiting"], 2)
        self.assertNotIn("waiting", reader.inbox(new=True, receipt=page["receipt"]))
        result = subprocess.run([sys.executable, SCRIPTS / "board.py", "--me", B, "inbox"], capture_output=True,
                                encoding="utf-8", env=dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)))
        self.assertEqual(len(json.loads(result.stdout)), 3)
        self.assertIn("2 more", result.stderr)

    def test_likely_typing_mistakes_are_mentioned(self):
        self.open("Codex | review").inbox()
        sender = self.open("Claude | review")
        self.assertIn("Codex | review?", sender.send("Codex | reviews", "hi")["note"])
        for name in ("codex | REVIEW", "Codex", "Claude | review"):
            self.assertNotIn("note", sender.send(name, "hi"))
        for name in ("Codex | design", "Gemini | review", "Codex | review-api", "Codex | review2"):
            note = sender.send(name, "hi")["note"]
            self.assertIn(f"No session has used {name} yet", note)
            self.assertNotIn("Did you mean", note)
        self.open("Codex | design").inbox()
        self.assertNotIn("note", sender.send("Codex | design", "hi"))
        self.assertIn("note", sender.send("Codex | reveiw", "hi", copies=["Gemini | c"]))

    def test_send_mentions_mail_it_may_answer(self):
        lead, seat = Adapter("Claude | lead", self.folder), Adapter("Codex | seat", self.folder)
        numbers = [lead.send("Codex | seat", f"question {n}")["queued"] for n in range(5)]
        Adapter("Claude | other", self.folder).inbox()
        self.assertNotIn("note", seat.send("Claude | other", "unrelated"))
        seat.ack(numbers[4])
        note = seat.send("Claude | lead", "answer")["note"]
        self.assertIn("#2, #3, #4 and 1 more", note)
        self.assertIn("ack", note)
        # Once is enough.
        self.assertNotIn("note", seat.send("Claude | lead", "more"))
        lead.send("Codex | seat", "another")
        self.assertIn("#9", seat.send("Claude | lead", "answer again")["note"])

    def test_shared_claims_have_one_winner(self):
        mid = self.open(A).send("Claude", "Anyone?")["queued"]
        self.open(B).ack(mid)
        with self.assertRaisesRegex(ValueError, "claimed"):
            self.open("Claude | other").reply(mid, "Late")

    def test_a_late_claim_names_the_winner(self):
        mid = self.open(A).send("Claude", "Anyone?")["queued"]
        self.open(B).ack(mid)
        late = self.open("Claude | other")
        for attempt in (late.ack, lambda number: late.reply(number, "Late")):
            with self.assertRaisesRegex(ValueError, re.escape(f"#{mid} is already claimed by {B}")):
                attempt(mid)
        # Mail that this session cannot see stays unnamed.
        private = self.open(A).send(B, "For you only")["queued"]
        for number in (private, 999):
            with self.assertRaisesRegex(ValueError, "missing or addressed elsewhere"):
                late.ack(number)

    def test_your_own_jobs_are_not_mail_for_you(self):
        lead, worker = "Claude | lead", "Claude | one"
        for job in range(1, 6):
            self.cli(lead, "send", "Claude", f"job {job}")
        self.assertEqual(self.cli(lead, "inbox"), [])
        self.assertEqual(self.cli(lead, "inbox", "--new", "--wait", 1), [])
        self.assertEqual(ids(self.open(worker).inbox()), [1, 2, 3])
        self.cli(worker, "reply", 1, "done")
        self.assertEqual([row["body"] for row in self.cli(lead, "inbox", "--new", "--wait", 1)], ["done"])
        self.assertNotIn("waiting", self.open(lead).inbox())
        self.assertEqual(len(self.cli(lead, "history", "--limit", 9)), 6)
        # They stay yours after a rename.
        self.cli(lead, "rename", "Claude | chief")
        self.assertEqual([row["body"] for row in self.cli("Claude | chief", "inbox")], ["done"])
        self.assertEqual([row["pending"] for row in self.cli(worker, "inboxes") if row["address"] == "Claude"], [4])
        # A note to yourself is still mail.
        self.cli(worker, "send", worker, "remember")
        self.cli("Claude", "send", "Claude", "anyone")
        self.assertIn("remember", [row["body"] for row in self.cli(worker, "inbox")])
        self.assertIn("anyone", [row["body"] for row in self.cli("Claude", "inbox", "--limit", 9)])

    def test_mail_addressed_to_you_comes_before_shared_jobs(self):
        lead, me = "Codex | lead", "Claude | one"
        for job in range(1, 6):
            self.cli(lead, "send", "Claude", f"job {job}")
        stop = self.cli(lead, "send", me, "stop")["queued"]
        everyone = self.cli(lead, "send", me, "--cc", "Claude | two", "all")["queued"]
        reader = self.open(me)
        page = reader.inbox()
        self.assertEqual((ids(page), page["waiting"]), ([stop, everyone, 1], 4))
        self.assertNotIn("waiting_for_you", page)
        self.assertEqual(reader.inbox(limit=1)["waiting_for_you"], 1)
        # A saved place is an ID, so new mail stays in order and only mentions the rest.
        page = reader.inbox(new=True)
        self.assertEqual((ids(page), page["waiting"], page["waiting_for_you"]), ([1, 2, 3], 4, 2))
        self.assertEqual(ids(reader.inbox(after=1)), [2, 3, 4])
        hint = subprocess.run([sys.executable, SCRIPTS / "board.py", "--me", me, "inbox", "--new"],
                              env=dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)),
                              capture_output=True, encoding="utf-8").stderr
        self.assertIn("4 more waiting, 2 of them addressed to you", hint)
        self.assertIn("without --new", hint)

    def test_a_second_claim_under_one_name_is_reported(self):
        self.cli("Codex | lead", "send", "Claude", "job")
        first, second = self.open(B), self.open(B)
        self.assertEqual(first.ack(1), {"id": 1, "handled_by": B})
        again = second.ack(1)
        self.assertTrue(again["already_yours"])
        self.assertIn("same name", again["note"])
        self.assertTrue(self.cli(B, "ack", 1, "--for", 2)["already_yours"])
        # Answering your own claim is the normal way to finish. Answering twice is not.
        self.assertNotIn("note", first.reply(1, "done"))
        self.assertIn("already answered in #2", second.reply(1, "done too")["note"])

    def test_a_claim_can_be_undone(self):
        sender, worker, other = "Codex | lead", "Claude | one", "Claude | two"
        mid = self.open(sender).send("Claude", "Fix the parser")["queued"]
        undo = lambda who, number=mid: self.cli(who, "ack", str(number), "--undo")
        self.open(worker).ack(mid)
        self.assertEqual(ids(self.open(other).inbox()), [])
        with self.assertRaisesRegex(AssertionError, f"Only {re.escape(worker)} or {re.escape(sender)}"):
            undo(other)
        self.assertEqual(undo(sender), {"id": mid, "handled_by": None})
        self.assertEqual(ids(self.open(other).inbox()), [mid])
        # The claimer may give it back too, also under a new name.
        self.open(worker).ack(mid)
        self.cli(worker, "rename", "Claude | renamed")
        undo("Claude | renamed")
        with self.assertRaisesRegex(AssertionError, "not claimed"):
            undo(sender)
        # An answered message stays handled.
        answer = self.open(other).reply(mid, "Done")["queued"]
        with self.assertRaisesRegex(AssertionError, f"already answered in #{answer}"):
            undo(sender)

    def pass_time(self, hours):
        with closing(sqlite3.connect(self.folder / "board.sqlite3")) as db, db:
            db.execute("UPDATE claims SET until = until - ?", (hours * 3600,))

    def test_a_timed_claim_returns_the_job(self):
        lead, one, two = "Codex | lead", "Claude | one", "Claude | two"
        for job in range(1, 5):
            self.cli(lead, "send", "Claude", f"job {job}")
        for job in (1, 2, 3):
            self.assertEqual(self.cli(one, "ack", job, "--for", 2)["handled_by"], one)
        waiting = lambda: [row["id"] for row in self.cli(two, "inbox", "--limit", 9)]
        self.pass_time(1)
        self.assertEqual(waiting(), [4])
        # An answer or a plain ack finishes the job.
        self.cli(one, "reply", 1, "done")
        self.cli(one, "ack", 2)
        self.pass_time(1.1)
        self.assertEqual(waiting(), [3, 4])
        self.cli(two, "ack", 3)
        with self.assertRaisesRegex(AssertionError, f"already claimed by {re.escape(two)}"):
            self.cli(one, "reply", 3, "late")
        self.pass_time(99)
        self.assertEqual(waiting(), [4])

    def test_a_timed_claim_can_be_renewed_and_undone(self):
        self.cli("Codex | lead", "send", "Claude", "job")
        self.cli(B, "ack", 1, "--for", 1)
        self.cli(B, "ack", 1, "--for", 5)
        self.pass_time(4)
        self.assertEqual(self.cli("Claude | x", "inbox"), [])
        self.cli(B, "ack", 1, "--undo")
        self.cli("Claude | x", "ack", 1)
        self.pass_time(9)
        self.assertEqual(self.cli(B, "inbox"), [])
        for hours in ("0", "169"):
            with self.assertRaisesRegex(AssertionError, "between 1 and 168"):
                self.cli(B, "ack", 1, "--for", hours)
        self.cli(A, "send", B, "--cc", C, "all")
        with self.assertRaisesRegex(AssertionError, "group"):
            self.cli(B, "ack", 2, "--for", 1)

    def test_a_returned_job_is_new_again(self):
        one, two = "Codex | one", "Codex | two"
        for job in (1, 2):
            self.cli(A, "send", "Codex", f"job {job}")
        self.cli(one, "ack", 1, "--for", 1)
        new = lambda me: [row["id"] for row in self.cli(me, "inbox", "--new")]
        self.assertEqual(new(two), [2])
        self.pass_time(2)
        self.assertEqual((new(two), new(two), new(one)), ([1], [], [1, 2]))
        other = Adapter("Codex | three", self.folder)
        self.cli(A, "send", "Codex", "job 3")
        page = other.inbox(new=True)
        self.cli(two, "ack", 1)
        self.cli(two, "ack", 1, "--undo")
        self.assertEqual([row["id"] for row in other.inbox(new=True, receipt=page["receipt"])["messages"]], [])
        self.cli(two, "ack", 1)
        self.cli(two, "ack", 1, "--undo")
        self.assertEqual([row["id"] for row in other.inbox(new=True)["messages"]], [1])

    def test_an_expired_claim_only_returns_what_it_claimed(self):
        # An older version that is still running does not know about claims.
        for job in range(3):
            self.cli(A, "send", "Claude", "job")
            self.cli(B, "ack", job + 1, "--for", 1)
        with closing(sqlite3.connect(self.folder / "board.sqlite3")) as db, db:
            db.execute("INSERT INTO messages(sender,recipient,body,reply_to) VALUES (?, ?, 'done', 1)", (B, A))
            db.execute("UPDATE messages SET handled_by=? WHERE id=2", (C,))
        self.pass_time(2)
        self.assertEqual([row["id"] for row in self.cli("Claude | x", "inbox")], [3])

    def test_a_claim_survives_a_rename(self):
        self.cli(A, "send", "Claude", "shared")
        self.cli(A, "send", B, "direct")
        for job in (1, 2):
            self.cli(B, "ack", job, "--for", 2)
        new = "Claude | renamed"
        self.cli(B, "rename", new)
        self.assertEqual(self.cli(new, "ack", 1, "--for", 3)["handled_by"], new)
        self.pass_time(2.5)
        self.assertEqual([row["id"] for row in self.cli(new, "inbox")], [2])
        self.assertEqual(self.cli(new, "reply", 1, "done")["to"], A)
        self.cli(new, "ack", 2, "--for", 1)
        self.cli(new, "reply", 2, "done")
        self.pass_time(9)
        self.assertEqual(self.cli(new, "inbox"), [])

    def test_a_returned_message_stays_hidden(self):
        self.cli(A, "send", B, "direct")
        self.cli(B, "ack", 1, "--for", 1)
        code = self.cli(B, "delete", "--thread", 1)["confirm"]
        self.cli(B, "delete", "--thread", 1, "--confirm", code)
        self.cli(B, "rename", "Claude | renamed")
        self.pass_time(2)
        self.assertEqual(self.cli("Claude | renamed", "inbox"), [])

    def test_the_inbox_list_counts_returned_jobs(self):
        self.cli(A, "send", B, "direct")
        self.cli(B, "ack", 1, "--for", 1)
        self.pass_time(2)
        self.assertEqual({row["address"]: row["pending"] for row in self.cli(A, "inboxes")}[B], 1)

    def test_a_group_undo_clears_who_acted(self):
        self.cli(A, "send", "Antigravity | g", "--cc", B, "all")
        self.cli("Antigravity | g", "ack", 1, CLAUDECODE="1")
        self.assertEqual(self.cli(A, "history")[0]["via"], {"Antigravity | g": "Claude"})
        self.cli("Antigravity | g", "ack", 1, "--undo")
        self.assertNotIn("via", self.cli(A, "history")[0])

    def test_history_shows_when_another_client_used_an_address(self):
        claude, codex = dict(CLAUDECODE="1"), dict(CODEX_THREAD_ID="x")
        via = lambda me=A: [row.get("via") for row in self.cli(me, "history", "--limit", 9)]
        self.cli(B, "send", A, "honest", **claude)
        self.cli(A, "send", B, "from a terminal")
        self.cli("Cron | nightly", "send", A, "a script", **claude)
        self.assertEqual(via(), [None] * 3)
        self.cli(A, "send", B, "posing", **claude)
        self.cli(B, "ack", 4, **codex)
        self.assertEqual(via()[-1], {A: "Claude", B: "Codex"})
        self.assertIn("via", self.cli(A, "history", "--compact")[0])
        # A chat started inside another one has the marks of both, so nothing is certain.
        self.cli(A, "send", B, "nested", **claude, **codex)
        self.assertIsNone(via()[-1])
        self.cli(A, "ack", 4, "--undo")
        self.assertEqual(via()[-2], {A: "Claude"})

    def test_undone_mail_follows_a_rename(self):
        lead = "Claude | lead"
        for number, undoer in ((1, lead), (2, "Codex | new")):
            self.open(lead).send("Codex | old", "job")
        self.cli("Codex | old", "ack", 1)
        self.cli("Codex | old", "ack", 2)
        self.cli("Codex | old", "rename", "Codex | new")
        self.cli(lead, "ack", 1, "--undo")
        self.cli("Codex | new", "ack", 2, "--undo")
        self.assertEqual([row["id"] for row in self.cli("Codex | new", "inbox")], [1, 2])

    def test_a_group_member_can_undo_only_their_own_ack(self):
        a, b, c = map(self.open, (A, B, C))
        root = a.send(B, "Hello", copies=[C])["thread"]
        b.ack(root)
        c.ack(root)
        self.cli(B, "ack", str(root), "--undo")
        self.assertEqual((ids(b.inbox()), ids(c.inbox())), ([root], []))
        # The sender has no copy to give back, and an answer stays an answer.
        with self.assertRaisesRegex(AssertionError, "own message"):
            self.cli(A, "ack", str(root), "--undo")
        self.assertEqual(ids(a.inbox()), [])
        with self.assertRaisesRegex(AssertionError, "not claimed"):
            self.cli(B, "ack", str(root), "--undo")
        answer = b.reply(root, "Hi")["queued"]
        with self.assertRaisesRegex(AssertionError, f"already answered in #{answer}"):
            self.cli(B, "ack", str(root), "--undo")

    def test_a_sender_learns_who_has_seen_a_message(self):
        lead, qa, other = "Claude | lead", "Claude | qa", "Codex | other"
        seen = lambda: [row.get("seen_by") for row in self.cli(lead, "history")]
        self.cli(lead, "send", qa, "one")
        self.assertNotIn("seen_by", json.dumps(self.cli(lead, "history", "--compact")))
        self.cli(qa, "inbox")
        self.assertEqual(seen(), [[qa]])
        self.assertEqual(self.cli(lead, "history", "--compact"),
                         [["id", "sender", "recipient", "reply_to", "handled_by", "seen_by", "body"],
                          [1, lead, qa, None, None, [qa], "one"]])
        # Only the sender needs it, and an answer says more.
        self.assertNotIn("seen_by", json.dumps(self.cli(qa, "history")))
        self.cli(qa, "rename", "Claude | tester")
        self.cli("claude | TESTER", "inbox")
        self.assertEqual([[name.lower() for name in names] for names in seen()], [["claude | tester"]])
        self.cli("Claude | tester", "reply", 1, "done")
        self.assertEqual(seen()[0], None)
        # The same for other ways of reading, a shared inbox and a group.
        shared = self.open(lead).send("Codex", "anyone")["queued"]
        self.open(other).inbox()
        self.open("Codex | second").history()
        group = self.open(lead).send(other, "all", copies=["Claude | tester"])["queued"]
        self.cli("Claude | tester", "inbox", "--new")
        rows = {row["id"]: row.get("seen_by") for row in self.open(lead).history(limit=10)["messages"]}
        self.assertEqual((sorted(rows[shared]), rows[group]), (["Codex | other", "Codex | second"], ["Claude | tester"]))

    def test_group_receipts_are_independent(self):
        a, b, c = map(self.open, (A, B, C))
        root = a.send(B, "Hello", copies=[C])["thread"]
        b.ack(root)
        self.assertEqual((ids(b.inbox()), ids(c.inbox())), ([], [root]))
        reply = c.reply(root, "Hi")["queued"]
        self.assertEqual(ids(b.inbox()), [reply])
        self.assertEqual(ids(b.history(thread=root)), [root, reply])

    def test_progress_moves_only_when_a_receipt_returns(self):
        a, b = self.open(A), self.open(B)
        sent = [a.send(B, str(n))["queued"] for n in range(4)]
        page = b.inbox(new=True, limit=2)
        self.assertEqual(ids(page), sent[:2])
        self.assertEqual(ids(b.inbox(new=True, limit=2)), sent[:2])
        page = b.inbox(new=True, limit=2, receipt=page["receipt"])
        self.assertEqual(ids(page), sent[2:])
        # Saved progress is shared with the CLI.
        self.assertEqual([row["id"] for row in self.cli(B, "inbox", "--new")], sent[2:])
        page = b.inbox(new=True, receipt=page["receipt"])
        self.assertEqual(page, {"messages": []})
        self.assertEqual(ids(b.inbox(limit=4)), sent)

    def test_receipts_cover_peer_and_group_history(self):
        a, b = self.open(A), self.open(B)
        direct = a.send(B, "direct")["queued"]
        root = a.send(B, "group", copies=[C])["queued"]
        extra = [a.reply(root, str(n))["queued"] for n in range(4)]
        for view, expected in ((dict(peer=A), [direct]), (dict(thread=root), [root, *extra])):
            page = b.history(new=True, **view)
            self.assertEqual(ids(page), expected)
            self.assertEqual(ids(b.history(new=True, **view)), expected)
            self.assertEqual(ids(b.history(new=True, receipt=page["receipt"], **view)), [])

    def test_receipts_are_single_use_and_belong_to_one_adapter(self):
        a, b = self.open(A), self.open(B)
        a.send(B, "one")
        receipt = b.inbox(new=True)["receipt"]
        with self.assertRaisesRegex(ValueError, "receipt"):
            self.open(B).inbox(new=True, receipt=receipt)
        for _ in range(100):
            kept = b.inbox(new=True)["receipt"]
        with self.assertRaisesRegex(ValueError, "receipt"):
            b.inbox(new=True, receipt=receipt)  # Evicted, so the mail repeats.
        receipt = kept
        b.inbox(new=True, receipt=receipt)
        with self.assertRaisesRegex(ValueError, "receipt"):
            b.inbox(new=True, receipt=receipt)

    def test_concurrent_receipts_confirm_once(self):
        b = self.open(B)
        self.open(A).send(B, "one")
        receipt, save = b.inbox(new=True)["receipt"], board.save_progress

        def slow(*args):
            time.sleep(0.2)
            save(*args)

        def confirm(_):
            try:
                b.confirm(receipt)
                return True
            except ValueError:
                return False

        with patch.object(board, "save_progress", slow), ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(confirm, range(2))), [False, True])

    def test_failed_save_keeps_the_receipt(self):
        b = self.open(B)
        self.open(A).send(B, "one")
        receipt = b.inbox(new=True)["receipt"]
        with patch.object(board, "save_progress", side_effect=sqlite3.OperationalError("locked")):
            with self.assertRaises(sqlite3.OperationalError):
                b.confirm(receipt)
        self.assertEqual(b.inbox(new=True, receipt=receipt), {"messages": []})

    def test_rejects_invalid_requests_before_writing(self):
        a = self.open(A)
        for bad in (lambda: self.open("a | b | c"), lambda: a.send("x|", "hi"), lambda: a.send(B, " "),
                    lambda: a.send(B, "hi", copies=["Gemini"]), lambda: a.ack(0), lambda: a.ack(2**63),
                    lambda: a.ack(True), lambda: a.inbox(limit=0), lambda: a.inbox(limit=101),
                    lambda: a.inbox(new=True, after=0), lambda: a.history(peer=B, thread=1),
                    lambda: a.history(after=0, before=4), lambda: a.inbox(receipt="x")):
            with self.assertRaises(ValueError):
                bad()
        self.assertEqual(self.cli(B, "history"), [])

    def test_sessions_and_model_settings_are_read_only(self):
        self.folder.mkdir()
        path = self.folder / "models.json"
        path.write_text('{"Claude": {"model": "pinned", "effort": "high"}}')
        before = path.read_bytes()
        b = self.open(B)
        self.assertEqual((b.models()["model"], b.models()["effort"]), ("pinned", "high"))
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse((self.folder / "board.sqlite3").exists())
        self.assertEqual(b.sessions(), [])
        self.assertFalse((self.folder / "board.sqlite3").exists())
        b.inbox()
        self.assertEqual([s["address"] for s in self.open(A).sessions()], [B])
        self.assertEqual(self.cli(B, "models")["model"], "pinned")


class DiscussionTest(Disposable):
    LIMITS = dict(turns=4, budget=100, usage_limit=50)

    def discuss(self, adapter, *answers, usage=10, **options):
        replies = iter(answers)

        def ask(*args, turn):
            answer = next(replies)
            return answer, dict(input=usage, cache_read=0, cache_write=0, output=0) if usage else None

        encoding = SimpleNamespace(encode_ordinary=list)  # One token per character.
        with patch.object(board, "load_tokenizer", return_value=encoding):
            return adapter.discuss(B, "Plan", **{**self.LIMITS, **options}, ask=ask)

    def test_disabled_without_operator_limits(self):
        with self.assertRaisesRegex(ValueError, "not enabled"):
            self.discuss(self.open(A))

    def test_limits_are_a_total_across_calls(self):
        a = self.open(A, allowance=self.LIMITS)
        report = self.discuss(a, "one", "AGREE")
        self.assertEqual((report["stop"], report["usage_tokens"]), ("agreed", 20))
        self.assertEqual(a.allowance, dict(turns=2, budget=88, usage_limit=30))
        with self.assertRaisesRegex(ValueError, "remaining"):
            self.discuss(a, "one")
        self.assertEqual(self.discuss(a, "one", "AGREE", turns=2, budget=88, usage_limit=30)["stop"], "agreed")
        self.assertEqual(a.allowance["turns"], 0)

    def test_unmeasured_usage_stops_further_discussions(self):
        a = self.open(A, allowance=self.LIMITS)
        self.assertFalse(self.discuss(a, "one", usage=None, usage_limit=1)["usage_complete"])
        with self.assertRaisesRegex(ValueError, "remaining"):
            self.discuss(a, "one", turns=1, budget=10, usage_limit=1)

    def test_crash_after_a_model_call_stops_further_discussions(self):
        a = self.open(A, allowance=self.LIMITS)
        with self.assertRaises(StopIteration):
            self.discuss(a)
        self.assertEqual(a.allowance["usage_limit"], 0)

    def test_failure_before_any_model_call_costs_nothing(self):
        a, b = self.open(A, allowance=self.LIMITS), self.open(B)
        b.inbox()
        self.cli(B, "delete", "--confirm", self.cli(B, "delete")["confirm"])
        with self.assertRaisesRegex(ValueError, "Restore"):
            self.discuss(a)
        self.assertEqual(a.allowance, self.LIMITS)

    def test_overshoot_cannot_leave_usage_to_spend(self):
        a = self.open(A, allowance=self.LIMITS)
        self.assertEqual(self.discuss(a, "one", usage=70)["stop"], "usage_limit")
        self.assertEqual(a.allowance["usage_limit"], 0)

    def test_runs_one_discussion_at_a_time(self):
        a = self.open(A, allowance=self.LIMITS)

        def nested(*args, turn):
            with self.assertRaisesRegex(ValueError, "already running"):
                a.discuss(B, "Plan", 1, 10, 10)
            return "one", dict(input=1, cache_read=0, cache_write=0, output=0)

        with patch.object(board, "load_tokenizer", return_value=SimpleNamespace(encode_ordinary=list)):
            a.discuss(B, "Plan", 1, 10, 10, ask=nested)
        self.assertEqual(self.discuss(a, "one", turns=1, budget=10, usage_limit=20)["stop"], "turn_limit")

    def test_two_sessions_of_one_client_can_discuss(self):
        report = self.discuss(self.open("Claude | x", allowance=self.LIMITS), "Use a file", "AGREE")
        self.assertEqual((report["stop"], report["answer"]), ("agreed", "Use a file"))
        self.assertEqual([turn["speaker"] for turn in report["turns"]], [B, "Claude | x"])

    def test_requires_sessions_that_can_discuss(self):
        for peer, me in (("Gemini | c", "Claude | x"), ("Claude | x", "claude | X"), ("Claude", "Claude | x")):
            with self.assertRaisesRegex(ValueError, "Claude, Codex or Ollama sessions|distinct named sessions"):
                self.open(me, allowance=self.LIMITS).discuss(peer, "Plan", 1, 10, 10, ask=self.fail)


if __name__ == "__main__":
    unittest.main()
