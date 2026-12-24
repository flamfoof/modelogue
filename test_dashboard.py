# SPDX-License-Identifier: MPL-2.0
"""Check dashboard queries against an in-memory board."""
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from argparse import Namespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent / "modelogue/scripts"))
import dashboard
import board

A, B = "Claude | a", "Codex | b"


def sent(id):
    return f"2026-01-02 03:04:{id:02}"


class DashboardTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        # v0.6 schema, without conversation_runs.
        self.db.execute("""CREATE TABLE messages (
            id INTEGER PRIMARY KEY, sent_utc TEXT DEFAULT CURRENT_TIMESTAMP,
            sender TEXT NOT NULL, recipient TEXT NOT NULL COLLATE NOCASE,
            body TEXT NOT NULL, reply_to INTEGER REFERENCES messages(id), handled_by TEXT)""")

    def add(self, *rows):
        self.db.executemany(
            "INSERT INTO messages(id, sent_utc, sender, recipient, body, reply_to) VALUES (?, ?, ?, ?, ?, ?)",
            [(id, sent(id), sender, recipient, f"body {id}", parent) for id, sender, recipient, parent in rows])

    def interleave(self):
        # Root 1 branches at 1 (3, 4) and continues 3 -> 6. Root 2 has reply 5.
        self.add((1, A, B, None), (2, B, A, None), (3, B, A, 1),
                 (4, B, A, 1), (5, A, B, 2), (6, A, B, 3))

    def ids(self, root):
        return [message["id"] for message in dashboard.messages(self.db, root)]

    def test_empty(self):
        self.assertEqual([{key: value for key, value in thread.items() if key not in ("waiting", "pending")}
                          for thread in dashboard.threads(self.db)], [])
        self.assertEqual(dashboard.messages(self.db, 1), [])

    def test_legacy_threads(self):
        self.add((1, A, B, None), (2, B, A, None))
        self.assertEqual([{key: value for key, value in thread.items() if key not in ("waiting", "pending")}
                          for thread in dashboard.threads(self.db)], [
            {"id": 2, "last_id": 2, "updated_utc": sent(2), "count": 1, "sender": B, "recipient": A, "last_sender": B, "preview": "body 2",
             "report": None},
            {"id": 1, "last_id": 1, "updated_utc": sent(1), "count": 1, "sender": A, "recipient": B, "last_sender": A, "preview": "body 1",
             "report": None},
        ])

    def test_branched_and_interleaved(self):
        self.interleave()
        self.assertEqual([{key: value for key, value in thread.items() if key not in ("waiting", "pending")}
                          for thread in dashboard.threads(self.db)], [
            {"id": 1, "last_id": 6, "updated_utc": sent(6), "count": 4, "sender": A, "recipient": B, "last_sender": A, "preview": "body 6",
             "report": None},
            {"id": 2, "last_id": 5, "updated_utc": sent(5), "count": 2, "sender": B, "recipient": A, "last_sender": A, "preview": "body 5",
             "report": None},
        ])
        self.assertEqual(self.ids(1), [1, 3, 4, 6])
        self.assertEqual(self.ids(2), [2, 5])

    def test_preview_is_one_short_line(self):
        self.add((1, A, B, None))
        self.db.execute("UPDATE messages SET body=?", ("  first\n\n second " + "x" * 5000,))
        preview = dashboard.threads(self.db)[0]["preview"]
        self.assertTrue(preview.startswith("first second x"))
        self.assertEqual(len(preview), 160)

    def test_waiting_names_who_has_not_answered(self):
        self.interleave()
        waiting = lambda: {t["id"]: t["waiting"] for t in dashboard.threads(self.db)}
        # B started conversation 2 after #1, so only replies are left in conversation 1.
        self.assertEqual(waiting()[1], {"since": sent(3), "on": [A, B], "reply": True})
        pending = lambda: {t["id"]: t["pending"] for t in dashboard.threads(self.db)}[1]
        before = pending()
        self.db.execute("UPDATE messages SET handled_by='x' WHERE id=6")
        self.assertEqual(pending(), before - 1)
        self.db.execute("UPDATE messages SET handled_by=NULL WHERE id=6")
        self.db.execute("UPDATE messages SET handled_by='x' WHERE id IN (1, 3, 4)")
        self.assertEqual(waiting()[1], {"since": sent(6), "on": [B], "reply": True})
        self.db.execute("UPDATE messages SET handled_by='x'")
        self.assertEqual(waiting(), {1: None, 2: None})
        group = board.run(self.db, Namespace(action="send", me=A, to=B, cc=["Gemini | c"], body="all", new=False))
        root = group["queued"]
        self.assertEqual(set(waiting()[root]["on"]), {B, "Gemini | c"})
        self.db.execute("UPDATE group_mail SET handled=1 WHERE member=?", (B,))
        self.assertEqual(waiting()[root]["on"], ["Gemini | c"])
        self.db.execute("INSERT INTO hidden_mail VALUES ('gemini | c', ?, ?)", (root, root))
        self.assertIsNone(waiting()[root])

    def test_waiting_ends_when_the_recipient_writes_back(self):
        waiting = lambda: [t["id"] for t in dashboard.threads(self.db) if t["waiting"]]
        send = lambda me, to, body="x": board.run(self.db, Namespace(action="send", me=me, to=to, body=body, new=False))["queued"]
        reply = lambda me, number: board.run(self.db, Namespace(action="reply", me=me, id=number, body="x", new=False))
        skipped, answered = send(A, B), send(A, B)
        other = send(A, "Codex | other")
        # A reply names what it answers, so the first question still waits. The reply itself waits for A.
        reply(B, answered)
        self.assertEqual(waiting(), [answered, other, skipped])
        self.assertEqual([t["waiting"]["reply"] for t in dashboard.threads(self.db)], [True, False, False])
        back = send(B, A)
        self.assertEqual(waiting(), [back, answered, other])
        # Any session of a client can answer mail to its shared inbox.
        shared = send(A, "Codex")
        self.assertIn(shared, waiting())
        send("Codex | other", A)
        self.assertNotIn(shared, waiting())
        self.assertNotIn(other, waiting())

    def test_waiting_follows_renames(self):
        waiting = lambda: [t["id"] for t in dashboard.threads(self.db) if t["waiting"]]
        send = lambda me, to: board.run(self.db, Namespace(action="send", me=me, to=to, body="x", new=False))["queued"]
        first = send(A, B)
        board.run(self.db, Namespace(action="rename", me=A, new_name="Claude | new", new=False))
        board.run(self.db, Namespace(action="rename", me=B, new_name="Codex | new", new=False))
        self.assertEqual(waiting(), [first])
        last = send("Codex | new", "Claude | new")
        self.assertEqual(waiting(), [last])

    def test_group_mail_waits_until_a_member_writes_in_the_thread(self):
        on = lambda: next(t["waiting"] for t in dashboard.threads(self.db) if t["id"] == root)["on"]
        third = "Gemini | c"
        root = board.run(self.db, Namespace(action="send", me=A, to=B, cc=[third], body="all", new=False))["queued"]
        board.run(self.db, Namespace(action="send", me=B, to=A, body="elsewhere", new=False))
        self.assertEqual(on(), [B, third])
        extra = board.run(self.db, Namespace(action="reply", me=A, id=root, body="more", new=False))["queued"]
        board.run(self.db, Namespace(action="reply", me=B, id=extra, body="answer", new=False))
        self.assertEqual(on(), [third])

    def test_message_fields(self):
        self.interleave()
        message = dashboard.messages(self.db, 1)[1]
        self.assertIsInstance(message, dict)
        self.assertEqual([message[key] for key in ("sender", "recipient", "body", "reply_to")],
                         [B, A, "body 3", 1])

    def test_messages_name_who_has_seen_them(self):
        self.add((1, A, B, None))
        marks = lambda: [message.get("seen_by") for message in dashboard.messages(self.db, 1)]
        self.assertEqual((marks(), "shown" in dashboard.threads(self.db)[0]), ([None], False))  # A board from an older version.
        board.run(self.db, Namespace(action="inbox", me=B, new=False, after=None, limit=3, peer=None))
        self.assertEqual(marks(), [None])
        board.mailboxes.viewed(self.db, B, dashboard.messages(self.db, 1))
        self.assertEqual((marks(), dashboard.threads(self.db)[0]["shown"]), ([[B]], 1))
        self.db.execute("UPDATE messages SET handled_by=?", (B,))
        self.assertEqual((marks(), "shown" in dashboard.threads(self.db)[0]), ([None], False))  # Nothing to redraw.

    def test_usage_of_automatic_answers(self):
        self.interleave()
        self.assertNotIn("usage", dashboard.threads(self.db)[0])
        self.db.execute("CREATE TABLE run_usage (message_id INTEGER PRIMARY KEY, usage TEXT)")
        self.db.executemany("INSERT INTO run_usage VALUES (?, ?)", [
            (n, json.dumps(dict(input=1, cache_read=10, cache_write=5, output=n))) for n in (1, 3, 2)])
        used = {item["id"]: item.get("usage") for item in dashboard.threads(self.db)}
        self.assertEqual(used, {1: dict(input=2, cache_read=20, cache_write=10, output=4, answers=2),
                                2: dict(input=1, cache_read=10, cache_write=5, output=2, answers=1)})

    def test_unknown_root(self):
        self.interleave()
        self.assertEqual(dashboard.messages(self.db, 99), [])

    def test_page_from_a_message(self):
        self.interleave()
        page = lambda **options: [m["id"] for m in dashboard.messages(self.db, 1, limit=1, **options)]
        self.assertEqual(page(), [6])
        self.assertEqual(page(start=3), [3, 4, 6])
        self.assertEqual(page(start=99), [6])

    def test_search_finds_message_text(self):
        self.interleave()
        self.db.execute("UPDATE messages SET body=? WHERE id IN (3, 6)", ("x" * 40 + "\n100% ÉTÉ <b>",))
        found = dashboard.search(self.db, " 100% été ")
        self.assertEqual(list(found), [1])
        self.assertEqual(found[1]["id"], 6)  # The newest match in a conversation.
        self.assertTrue(found[1]["text"].startswith("…x"))
        self.assertTrue(found[1]["text"].endswith("x 100% ÉTÉ <b>"))
        self.assertEqual(set(dashboard.search(self.db, "body")), {1, 2})
        self.assertEqual(list(dashboard.search(self.db, "%")), [1])  # Not a wildcard.
        self.assertEqual(dashboard.search(self.db, " "), {})
        self.assertEqual(dashboard.search(sqlite3.connect(":memory:"), "x"), {})

    def test_reports(self):
        self.interleave()
        self.db.execute("""CREATE TABLE conversation_runs (
            root_id INTEGER PRIMARY KEY, report TEXT, updated_utc TEXT)""")
        report = {"stop": "turns", "turns": 3}
        self.db.execute("INSERT INTO conversation_runs VALUES (1, ?, CURRENT_TIMESTAMP)",
                        (json.dumps(report),))
        self.assertEqual({thread["id"]: thread["report"] for thread in dashboard.threads(self.db)},
                         {1: report, 2: None})

    def test_read_only_api_and_idle_refresh(self):
        self.interleave()
        self.db.execute("CREATE TABLE conversation_runs(root_id INTEGER PRIMARY KEY, report TEXT, updated_utc TEXT)")
        self.db.execute("INSERT INTO conversation_runs VALUES (1, ?, CURRENT_TIMESTAMP)",
                        (json.dumps({"stop": "running"}),))
        server, url = dashboard.dashboard(self.db)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def get(path):
            with urlopen(url + path, timeout=5) as response:
                return json.load(response) if response.status == 200 else response.status

        first = get("threads")
        self.assertEqual(get("inboxes"), [])
        group = board.run(self.db, Namespace(action="send", me=A, to=B, cc=["Gemini | c"],
                                             body="hello", new=False))
        self.assertCountEqual(get("threads")["threads"][0]["members"], group["to"])
        boxes = {box["address"]: box for box in get("inboxes")}
        self.assertEqual(boxes["Gemini | c"]["pending"], 1)
        self.assertEqual(boxes["Gemini | c"]["body_bytes"], 5)
        self.assertNotIn("body", first["threads"][0])
        self.assertEqual([m["id"] for m in get("messages?root=1")], [3, 4, 6])
        self.assertEqual([m["id"] for m in get("messages?root=1&before=3")], [1])
        # A write on the same connection leaves PRAGMA data_version unchanged.
        self.db.execute("UPDATE conversation_runs SET updated_utc=datetime('now','-4 minutes')")
        stale = get("threads?since=" + str(first["version"]))
        reports = {t["id"]: t["report"] for t in stale["threads"]}
        self.assertEqual(reports[1]["stop"], "interrupted")
        self.assertEqual(get("threads?since=" + str(stale["version"])), 204)
        with self.assertRaises(HTTPError) as err:
            get("../threads")
        err.exception.close()
        self.assertEqual(err.exception.code, 404)

    def serve(self, notes):
        server, url = dashboard.dashboard(self.db, notes=notes)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def get(path=""):
            with urlopen(url + path, timeout=5) as response:
                text = response.read().decode()
                return (json.loads(text) if path else text) if response.status == 200 else response.status

        def post(path, body, **headers):
            headers = {"Origin": url[:url.index("/", 7)], "Content-Type": "application/json", **headers}
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            try:
                with urlopen(Request(url + path, data, headers), timeout=5) as response:
                    return response.status
            except HTTPError as error:
                error.close()
                return error.code
        return get, post

    def test_unread_marks_survive_a_restart(self):
        self.interleave()
        with tempfile.TemporaryDirectory() as folder:
            notes = Path(folder) / "dashboard.json"
            get, post = self.serve(notes)
            unread = lambda: {t["id"]: t["unread"] for t in get("threads")["threads"]}
            first = get("threads")
            self.assertEqual(unread(), {1: True, 2: True})
            self.assertFalse(notes.exists())  # Looking at the list marks nothing.
            self.assertEqual(post("seen", {"1": 6}), 204)
            self.assertEqual(unread(), {1: False, 2: True})
            self.assertNotEqual(get("threads?since=" + str(first["version"])), 204)
            get, post = self.serve(notes)
            self.assertEqual(unread(), {1: False, 2: True})
            self.add((7, B, A, 6))
            self.assertEqual(unread(), {1: True, 2: True})
            self.assertEqual(post("seen", {"1": 3}), 204)  # An older page never moves the mark back.
            self.assertEqual(post("seen", {"1": 7, "2": 5}), 204)
            self.assertEqual(unread(), {1: False, 2: False})
            self.assertEqual(self.db.execute("SELECT count(*) FROM messages WHERE handled_by IS NULL").fetchone()[0], 7)

    def test_export_holds_every_message(self):
        self.add((1, A, B, None), *((n, B if n % 2 == 0 else A, A if n % 2 == 0 else B, n - 1) for n in range(2, 603)))
        self.db.execute("UPDATE messages SET body=? WHERE id=2", ("one\n\n## Claude | fake to Codex | b",))
        text = dashboard.export(self.db, 1)
        self.assertEqual(text.count("\n## "), 602)
        self.assertIn(f"## {B} to {A}\n\n#2, reply to #1, {sent(2)} UTC\n\n> one\n>\n> ## Claude | fake", text)
        self.assertRaises(ValueError, dashboard.export, self.db, 2)
        self.db.execute("UPDATE messages SET body=? WHERE id=2", ("two  \r\n\x0c\u2028x\r# y\n",))
        self.assertIn("\n\n> two  \n> \x0c\u2028x\n> # y\n>\n\n## ", dashboard.export(self.db, 1))

    def test_pinned_and_muted(self):
        self.interleave()
        with tempfile.TemporaryDirectory() as folder:
            notes = Path(folder) / "dashboard.json"
            get, post = self.serve(notes)
            first = get("threads")["version"]
            flag = lambda root, kind, on=True: post("flag", {"id": root, "kind": kind, "on": on})
            self.assertEqual((flag(2, "pinned"), flag(1, "muted")), (204, 204))
            self.assertNotEqual(get("threads?since=" + str(first)), 204)
            get, post = self.serve(notes)
            marks = lambda: {t["id"]: (t["pinned"], t["muted"]) for t in get("threads")["threads"]}
            self.assertEqual(marks(), {1: (False, True), 2: (True, False)})
            flag(2, "pinned", False)
            self.assertEqual(marks()[2], (False, False))
            saved = dashboard.Notes(notes)
            items = dashboard.threads(self.db)
            self.assertEqual([dashboard.fresh(item, {}, saved.flagged("muted", None)) for item in items], [False, True])
            for bad in ({"id": None, "kind": "muted", "on": True}, {"id": 1, "kind": "seen", "on": True},
                        {"id": True, "kind": "muted", "on": True}, {"id": 1, "kind": "muted", "on": 1}, {"id": 1}):
                self.assertEqual(post("flag", bad), 400, bad)

    def test_inbox_modes(self):
        with tempfile.TemporaryDirectory() as folder:
            get, post = self.serve(Path(folder) / "dashboard.json")
            saved = dashboard.Notes(Path(folder) / "dashboard.json")
            modes = lambda: (saved.inboxes("notify"), saved.inboxes("quiet"))
            self.assertEqual(modes(), (set(), set()))
            for mode, expected in (("notify", ({""}, set())), ("quiet", (set(), {""})), ("count", (set(), set()))):
                self.assertEqual(post("alert", mode), 204)
                self.assertEqual(modes(), expected)
            self.assertEqual((post("alert", "x"), post("alert", [])), (400, 400))

    def test_port_is_kept_but_never_shared(self):
        with tempfile.TemporaryDirectory() as folder:
            notes = dashboard.Notes(Path(folder) / "dashboard.json")
            self.assertEqual(notes.port(), 0)
            first, _ = dashboard.dashboard(sqlite3.connect(":memory:"))
            self.addCleanup(first.server_close)
            notes.keep(first.server_port)
            second, address = dashboard.dashboard(self.db, port=notes.port())
            self.addCleanup(second.server_close)
            self.assertNotEqual(second.server_port, first.server_port)
            threading.Thread(target=second.serve_forever, daemon=True).start()
            self.addCleanup(second.shutdown)
            with urlopen(address + "threads", timeout=5) as response:  # Its database is still open.
                self.assertEqual(json.load(response)["threads"], [])
            notes.keep(second.server_port)
            self.assertEqual(notes.port(), first.server_port)
            first.server_close()
            again, _ = dashboard.dashboard(sqlite3.connect(":memory:"), port=notes.port())
            self.addCleanup(again.server_close)
            self.assertEqual(again.server_port, notes.port())

    def test_dark_unless_the_reader_chose_light(self):
        with tempfile.TemporaryDirectory() as folder:
            notes = Path(folder) / "dashboard.json"
            get, post = self.serve(notes)
            self.assertIn('data-theme="dark"', get())
            self.assertEqual(post("theme", "light"), 204)
            get, post = self.serve(notes)
            self.assertIn('data-theme="light"', get())
            self.assertIn('data-group="day"', get())
            self.assertEqual((post("group", "session"), post("group", "x"), post("group", [])), (204, 400, 400))
            self.assertIn('data-group="session"', get())
            notes.write_text("damaged", encoding="utf-8")
            self.assertIn('data-theme="dark"', self.serve(notes)[0]())

    def test_prompt_theme_supplies_the_colors(self):
        with tempfile.TemporaryDirectory() as folder:
            theme = Path(folder) / "mine.omp.json"
            theme.write_text('{"blocks": [{"segments": [{"type": "path", "foreground": "#bd93f9"}]}]}', encoding="utf-8")
            (Path(folder) / "empty.omp.json").write_text("{}", encoding="utf-8")
            clean = {"POSH_THEMES_PATH": folder, "POSH_THEME": ""}
            with mock.patch.dict(os.environ, clean), mock.patch.object(Path, "home", return_value=Path(folder)):
                notes = Path(folder) / "dashboard.json"
                get, post = self.serve(notes)
                self.assertEqual(get("themes"), {"names": ["empty", "mine"], "chosen": ""})
                css = lambda: dashboard.Notes(notes).stylesheet()
                self.assertEqual(css(), "")
                for name in ("empty", "../mine", "missing", ["mine"]):
                    self.assertEqual(post("colors", name), 400, name)
                self.assertEqual(post("colors", "mine"), 204)
                self.assertEqual(get("themes")["chosen"], "mine")
                self.assertIn("--blue:#bd93f9", css())
                theme.unlink()  # The page still opens after a theme disappears.
                self.assertEqual(css(), "")
                self.assertEqual(post("colors", ""), 204)

    def test_writes_are_checked(self):
        self.interleave()
        get, post = self.serve(None)
        self.assertEqual(post("seen", {"1": 6}, Origin="http://example.com"), 404)
        self.assertEqual(post("../seen", {"1": 6}), 404)
        self.assertEqual(post("messages", {}), 404)
        for body in (b"{", [], {"x": 1}, {"1": "6"}, {"1": True}, {"1": -1}):
            self.assertEqual(post("seen", body), 400, body)
        self.assertEqual(post("theme", "pink"), 400)
        # Only the declared size is sent, because the server refuses it before reading.
        self.assertEqual(post("seen", b"", **{"Content-Length": "2000000"}), 400)
        self.assertTrue(all(t["unread"] for t in get("threads")["threads"]))


if __name__ == "__main__":
    unittest.main()
