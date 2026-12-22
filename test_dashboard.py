# SPDX-License-Identifier: MPL-2.0
"""Check dashboard queries against an in-memory board."""
import json
import sqlite3
import sys
import threading
import unittest
from argparse import Namespace
from urllib.error import HTTPError
from urllib.request import urlopen
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "modelogue/scripts"))
import dashboard
import board

A, B = "Claude | a", "Codex | b"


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
            "INSERT INTO messages(id, sender, recipient, body, reply_to) VALUES (?, ?, ?, ?, ?)",
            [(id, sender, recipient, f"body {id}", parent) for id, sender, recipient, parent in rows])

    def interleave(self):
        # Root 1 branches at 1 (3, 4) and continues 3 -> 6. Root 2 has reply 5.
        self.add((1, A, B, None), (2, B, A, None), (3, B, A, 1),
                 (4, B, A, 1), (5, A, B, 2), (6, A, B, 3))

    def ids(self, root):
        return [message["id"] for message in dashboard.messages(self.db, root)]

    def test_empty(self):
        self.assertEqual(dashboard.threads(self.db), [])
        self.assertEqual(dashboard.messages(self.db, 1), [])

    def test_legacy_threads(self):
        self.add((1, A, B, None), (2, B, A, None))
        self.assertEqual(dashboard.threads(self.db), [
            {"id": 2, "last_id": 2, "count": 1, "sender": B, "recipient": A, "report": None},
            {"id": 1, "last_id": 1, "count": 1, "sender": A, "recipient": B, "report": None},
        ])

    def test_branched_and_interleaved(self):
        self.interleave()
        self.assertEqual(dashboard.threads(self.db), [
            {"id": 1, "last_id": 6, "count": 4, "sender": A, "recipient": B, "report": None},
            {"id": 2, "last_id": 5, "count": 2, "sender": B, "recipient": A, "report": None},
        ])
        self.assertEqual(self.ids(1), [1, 3, 4, 6])
        self.assertEqual(self.ids(2), [2, 5])

    def test_message_fields(self):
        self.interleave()
        message = dashboard.messages(self.db, 1)[1]
        self.assertIsInstance(message, dict)
        self.assertEqual([message[key] for key in ("sender", "recipient", "body", "reply_to")],
                         [B, A, "body 3", 1])

    def test_unknown_root(self):
        self.interleave()
        self.assertEqual(dashboard.messages(self.db, 99), [])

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


if __name__ == "__main__":
    unittest.main()
