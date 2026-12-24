# SPDX-License-Identifier: MPL-2.0
"""Check that each mail scope keeps other projects out. Everything runs in disposable folders."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

SCRIPTS = Path(__file__).resolve().parent / "modelogue/scripts"
sys.path.insert(0, str(SCRIPTS))

import board
import dashboard
import mcp_server
import scopes

A, B = "Claude | app", "Codex | app"


class ScopeTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        environment = patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        environment.start()
        self.addCleanup(environment.stop)

    def repo(self, name, remote=None):
        path = self.root / name
        (path / ".git").mkdir(parents=True)
        (path / "src").mkdir()
        self.remote(path, remote)
        return path

    def remote(self, path, url):
        (path / ".git/config").write_text("[core]\n\tbare = false\n" + (f'[remote "origin"]\n\turl = {url}\n' if url else ""))

    def cli(self, folder, me, *args, code=0):
        result = subprocess.run([sys.executable, SCRIPTS / "board.py", "--me", me, *map(str, args)], cwd=folder,
                                capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, code, result.stderr)
        self.errors = result.stderr
        return json.loads(result.stdout) if not code else result.stderr

    def bodies(self, folder, me=B, *options):
        return [row["body"] for row in self.cli(folder, me, *options, "inbox")]

    def place(self, folder, scope="project"):
        """Use the inbox once, because only then does a repository get a permanent one."""
        return scopes.prepare(scopes.resolve(scope, folder))[0].folder

    def test_everything_is_shared_until_a_scope_is_chosen(self):
        one, two = self.repo("one"), self.repo("two")
        self.cli(one, A, "send", B, "hello")
        self.assertEqual(self.bodies(two), ["hello"])
        self.assertEqual(self.cli(one, A, "scope")["scope"], "global")

    def test_identical_names_do_not_meet_across_projects(self):
        one, two = self.repo("one"), self.repo("two")
        self.cli(one, A, "scope", "project")
        sent = self.cli(one, A, "send", B, "secret")["queued"]
        self.assertEqual(self.bodies(one / "src"), ["secret"])
        self.assertEqual(self.bodies(two), [])
        self.assertEqual([row["address"] for row in self.cli(two, B, "sessions")], [B])
        self.assertEqual(self.cli(two, B, "history"), [])
        self.assertNotIn(A, json.dumps(self.cli(two, B, "inboxes")))
        self.assertNotIn("one", json.dumps(self.cli(two, B, "scope")))
        self.cli(two, B, "ack", sent, code=2)
        self.cli(two, B, "reply", sent, "stolen", code=2)
        self.assertEqual(self.bodies(one), ["secret"])

    def test_listing_sessions_changes_nothing(self):
        one = self.repo("one")
        self.cli(one, A, "scope", "project")
        before = sorted(self.root.rglob("*"))
        self.assertEqual(self.cli(one, A, "sessions"), [])
        self.assertIn("No session has used", self.errors)
        self.assertEqual(sorted(self.root.rglob("*")), before)
        self.cli(one, A, "inbox")
        board = self.place(one) / "board.sqlite3"
        content = board.read_bytes()
        self.assertEqual([row["address"] for row in self.cli(one, B, "sessions")], [A])
        self.assertEqual(self.errors, "")
        self.assertEqual(board.read_bytes(), content)

    def test_listing_sessions_reads_a_board_from_before_archiving(self):
        folder = self.home / ".modelogue"
        folder.mkdir()
        with closing(sqlite3.connect(folder / "board.sqlite3")) as db:
            self.assertEqual(self.cli(self.root, A, "sessions"), [])
            db.execute("CREATE TABLE sessions (address TEXT, last_seen_utc TEXT, offline INTEGER)")
            db.execute("INSERT INTO sessions VALUES (?, '2026-01-01 00:00:00', 0)", (B,))
            db.commit()
        self.assertEqual([row["address"] for row in self.cli(self.root, A, "sessions")], [B])

    def test_listing_sessions_never_recreates_a_board_that_just_moved(self):
        folder = self.root / "moved"
        folder.mkdir()
        path = folder / "board.sqlite3"
        path.touch()
        connect = sqlite3.connect

        def move_first(*args, **options):
            path.unlink(missing_ok=True)
            return connect(*args, **options)

        with patch.object(board.sqlite3, "connect", move_first):
            self.assertEqual(board.sessions(folder), [])
        self.assertFalse(path.exists())

    def test_listing_sessions_reports_a_damaged_board(self):
        path = self.root / "board.sqlite3"
        path.write_bytes(b"not a database" * 100)
        with self.assertRaises(sqlite3.DatabaseError):
            board.sessions(self.root)
        self.assertEqual(path.read_bytes(), b"not a database" * 100)

    def test_listing_sessions_reads_one_state_of_the_board(self):
        folder = self.root / "100% #1"  # These characters have a meaning in a SQLite address.
        folder.mkdir()
        path = folder / "board.sqlite3"
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE sessions (address TEXT, last_seen_utc TEXT, offline INTEGER)")
            db.execute("INSERT INTO sessions VALUES (?, '2026-01-01 00:00:00', 0)", (A,))
            db.commit()
        connect = sqlite3.connect
        attempts = []

        class Interrupted(sqlite3.Connection):
            def execute(self, query, *args):
                if "FROM sessions" in query:
                    # Another program archives A and adds B between the two reads.
                    with closing(connect(path, timeout=0)) as other:
                        try:
                            other.executescript(f"""BEGIN;
                                CREATE TABLE mailbox_state (address TEXT);
                                INSERT INTO mailbox_state VALUES ('{A}');
                                INSERT INTO sessions VALUES ('{B}', '2026-01-01 00:00:00', 0);
                                COMMIT;""")
                            attempts.append("saved")
                        except sqlite3.OperationalError:
                            attempts.append("had to wait")
                return super().execute(query, *args)

        with patch.object(board.sqlite3, "connect", lambda *args, **options: connect(*args, factory=Interrupted, **options)):
            self.assertEqual([row["address"] for row in board.sessions(folder)], [A])
        self.assertEqual(len(attempts), 1)

    def test_directory_scope_uses_the_exact_folder(self):
        one = self.repo("one")
        self.cli(one, A, "scope", "directory")
        self.cli(one, A, "send", B, "here")
        self.assertEqual(self.bodies(one / "src"), [])
        self.assertEqual(self.bodies(one / "src", B, "--folder", ".."), ["here"])

    def test_one_command_can_use_another_scope(self):
        one = self.repo("one")
        self.cli(one, A, "send", B, "old mail")
        self.cli(one, A, "scope", "project")
        self.assertEqual(self.bodies(one), [])
        self.assertIn("--scope global", self.errors)
        self.assertEqual(self.bodies(one, B, "--scope", "global"), ["old mail"])
        self.assertEqual(self.bodies(one), [])
        self.assertNotIn("--scope global", self.errors)

    def test_folders_outside_a_repository_use_the_global_inbox(self):
        self.assertEqual(self.place(self.root), self.home / ".modelogue")

    def test_clones_of_one_repository_share(self):
        urls = ["https://github.com/Team/App.git", "git@github.com:team/app.git", "ssh://git@github.com:22/team/app/",
                "https://user:hunter2@github.com/team/app"]
        places = {self.place(self.repo(f"clone{i}", url)) for i, url in enumerate(urls)}
        self.assertEqual(len(places), 1)
        for other in ("https://gitlab.com/team/app.git", "https://github.com/fork/app.git", None, "../app.git", "C:\\app.git"):
            self.assertNotIn(self.place(self.repo(f"other{len(list(self.root.iterdir()))}", other)), places)

    def test_different_repositories_with_similar_addresses_stay_apart(self):
        urls = ["ssh://host:2222/Team/app.git", "ssh://host:3333/Team/app.git", "ssh://host:2222/team/app.git",
                "ssh://host/Team/app.git", "https://host:8443/Team/app.git"]
        places = [self.place(self.repo(f"server{i}", url)) for i, url in enumerate(urls)]
        self.assertEqual(len(set(places)), len(urls))
        for i, url in enumerate(["alice@box:app.git", "bob@box:app.git", "git@box:team/my app.git",
                                 "git@box:team/my other.git", "https://h/git?repo=a", "https://h/git?repo=b", "https://h/git?a", "https://h/git?b"]):
            place = self.place(self.repo(f"odd{i}", url))
            self.assertNotIn(place, places)
            places.append(place)
        # On an ordinary server, the short form starts in the user's home folder.
        for i, url in enumerate(["git@host:Team/app.git", "https://host/Team/app.git"]):
            place = self.place(self.repo(f"form{i}", url))
            self.assertNotIn(place, places)
            places.append(place)
        for i, url in enumerate(["git@host:Team/app", "https://host/Team/app"]):
            self.assertNotIn(self.place(self.repo(f"bare{i}", url)), places)
        same = ["git@host:/Team/app.git", "ssh://git@HOST:22/Team/app.git/", "ssh://host/Team/app.git"]
        self.assertEqual({self.place(self.repo(f"same{i}", url)) for i, url in enumerate(same)}, {places[3]})

    def test_worktrees_share_and_submodules_do_not(self):
        main = self.repo("main")
        (main / ".git/worktrees/side").mkdir(parents=True)
        (main / ".git/worktrees/side/commondir").write_text("../..\n")
        (main / ".git/modules/lib").mkdir(parents=True)
        for name, target in (("side", "worktrees/side"), ("main/lib", "modules/lib")):
            (self.root / name).mkdir()
            (self.root / name / ".git").write_text(f"gitdir: {(main / '.git' / target).as_posix()}\n")
        self.assertEqual(self.place(self.root / "side"), self.place(main))
        self.assertNotEqual(self.place(main / "lib"), self.place(main))

    def test_adding_a_remote_keeps_the_inbox(self):
        one = self.repo("one")
        self.cli(one, A, "scope", "project")
        self.cli(one, A, "send", B, "early")
        self.remote(one, "https://github.com/team/app")
        self.assertEqual(self.bodies(one), ["early"])

    def test_a_new_repository_at_an_old_path_starts_empty(self):
        one = self.repo("one")
        self.cli(one, A, "scope", "project")
        self.cli(one, A, "send", B, "secret")
        shutil.rmtree(one)
        self.assertEqual(self.bodies(self.repo("one")), [])

    def test_renaming_the_folder_or_origin_keeps_the_inbox(self):
        one = self.repo("one", "https://github.com/up/app")
        self.cli(one, A, "scope", "project")
        self.cli(one, A, "send", B, "kept")
        self.remote(one, "https://github.com/me/app")
        two = one.rename(self.root / "two")
        self.assertEqual(self.bodies(two), ["kept"])
        self.assertEqual(self.bodies(self.repo("upstream", "https://github.com/up/app")), ["kept"])
        self.assertEqual(self.bodies(self.repo("fork", "https://github.com/me/app")), [])

    def test_clones_join_a_project_that_added_its_origin_later(self):
        one = self.repo("one")
        first = self.place(one)
        self.remote(one, "https://github.com/team/app")
        self.assertEqual(self.place(one), first)
        self.assertEqual(self.place(self.repo("two", "https://github.com/team/app")), first)

    def test_two_first_users_share_the_inbox(self):
        for url in (None, "https://github.com/team/app"):
            one = self.repo(f"one{bool(url)}", url)
            first, second = scopes.resolve("project", one), scopes.resolve("project", one)
            places = [scopes.prepare(first)[0], scopes.prepare(second)[0], scopes.resolve("project", one)]
            self.assertEqual(len({place.folder for place in places}), 1)

    def test_looking_does_not_create_anything(self):
        one = self.repo("one")
        scopes.resolve("project", one)
        self.assertEqual([path.name for path in (one / ".git").iterdir()], ["config"])
        self.assertFalse((self.home / ".modelogue").exists())

    def test_damaged_repositories_stop(self):
        one = self.repo("one")
        (one / ".git/modelogue").write_text("../../elsewhere")
        broken = self.root / "broken"
        broken.mkdir()
        (broken / ".git").write_text("gitdir: ../missing/.git/worktrees/broken\n")
        for folder in (one, broken):
            with self.assertRaises(ValueError):
                scopes.resolve("project", folder)

    def test_an_empty_subfolder_inbox_points_to_its_parent(self):
        one = self.repo("one")
        self.cli(one, A, "scope", "directory")
        self.cli(one, A, "send", B, "here")
        self.assertEqual(self.bodies(one / "src"), [])
        self.assertIn("--folder", self.errors)
        self.bodies(one)
        self.assertNotIn("--folder", self.errors)

    def test_an_empty_inbox_says_where_the_mail_is(self):
        app, tool = self.repo("app"), self.repo("tool")
        self.cli(app, A, "scope", "project")
        self.cli(app, A, "send", B, "hello")
        before = sorted(self.home.rglob("*"))
        for command in ("inbox", "history"):
            self.assertEqual(self.cli(tool, B, command), [])
            self.assertIn(f"{B} has mail in the inbox for app", self.errors)
            self.assertIn("--folder", self.errors)
        self.assertGreaterEqual(len(before) + 3, len(sorted(self.home.rglob("*"))))
        # A misspelled own name, and nothing to say about an ordinary empty inbox.
        self.cli(app, A, "send", "Codex | reviewer", "hello")
        self.cli(app, "Codex | reviewr", "inbox")
        self.assertIn("Codex | reviewer?", self.errors)
        self.cli(app, "Codex | reviewer", "inbox")
        self.assertEqual(self.errors, "")
        self.cli(app, B, "ack", "1")
        self.cli(app, B, "inbox")
        self.assertEqual(self.errors, "")
        self.cli(tool, A, "send", B, "here too")
        self.cli(tool, B, "inbox", "--new")
        self.cli(tool, B, "inbox", "--new")
        self.assertEqual(self.errors, "")

    def test_sending_names_a_separate_inbox(self):
        one = self.repo("one")
        self.assertNotIn("inbox", self.cli(one, A, "send", B, "x"))
        self.assertEqual(self.cli(one, A, "--scope", "project", "send", B, "x")["inbox"], "one")

    def test_open_servers_stop_after_the_inbox_changes(self):
        one = self.repo("one")
        for folder in (None, str(one)):
            scopes.save("global")
            check = mcp_server.watch(folder)
            check()
            scopes.save("project")
            with self.assertRaisesRegex(ValueError, "[Rr]estart|--folder"):
                check()

    def test_credentials_are_never_stored(self):
        one = self.repo("one", "https://user:hunter2@github.com/team/app?token=hunter2")
        self.cli(one, A, "scope", "project")
        self.cli(one, A, "send", B, "hello")
        for path in [*self.home.rglob("*.json"), one / ".git/modelogue"]:
            self.assertNotIn("hunter2", path.read_text())

    def test_bad_settings_stop_instead_of_sharing(self):
        one = self.repo("one")
        self.cli(one, A, "scope", "project")
        for content in ("{", '{"scope": "everyone"}', "[]", "{}", '{"scope": null}'):
            (self.home / ".modelogue/settings.json").write_text(content)
            self.assertIn("settings.json", self.cli(one, A, "send", B, "x", code=2))
        self.assertEqual(self.cli(one, A, "scope", "project")["scope"], "project")

    def test_model_settings_stay_shared(self):
        one = self.repo("one")
        self.cli(one, A, "scope", "project")
        self.assertEqual(Path(self.cli(one, A, "models")["file"]), self.home / ".modelogue/models.json")

    def server(self, folder, *args, scripts=SCRIPTS):
        return subprocess.run([sys.executable, scripts / "mcp_server.py", "--me", B, *args], cwd=folder,
                              stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8")

    def test_server_entries_without_a_folder_only_serve_the_global_inbox(self):
        one = self.repo("one")
        self.cli(one, A, "scope", "project")
        self.assertIn("--folder", self.server(one).stderr)

    def test_server_refuses_its_own_folder_as_the_project(self):
        self.cli(self.root, A, "scope", "project")
        # A download without Git resolves to the global inbox, which must not hide the mistake.
        shutil.copytree(SCRIPTS, self.root / "download/scripts", ignore=shutil.ignore_patterns("__pycache__"))
        for skill in (SCRIPTS.parent, self.root / "download"):
            self.assertIn("--project", self.server(skill, "--folder", ".", scripts=skill / "scripts").stderr)

    def test_server_names_its_inbox(self):
        one = self.repo("one")
        for scope in ("global", None):
            self.assertNotIn("inbox is", mcp_server.instructions(B, scopes.resolve(scope, one), scope))
        self.assertIn("project one", mcp_server.instructions(B, scopes.resolve("project", one), "project"))
        self.assertIn("not in a Git repository", mcp_server.instructions(B, scopes.resolve("project", self.root), "project"))

    def test_server_uses_the_open_folder(self):
        one = self.repo("one")
        self.cli(one, A, "scope", "project")
        self.server(one / "src", "--folder", ".")
        self.assertTrue(self.place(one).exists())

    def test_dashboard_lists_every_inbox(self):
        one, two = self.repo("one"), self.repo("two")
        self.cli(one, A, "scope", "project")
        self.cli(one, A, "send", B, "first")
        self.cli(two, A, "send", B, "second")
        server, url = dashboard.dashboard(*dashboard.boards(two))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def get(path):
            with urlopen(url + path, timeout=5) as response:
                return json.load(response)

        listed = get("places")
        self.assertTrue(all(place["updated_utc"] and place["unread"] == 1 for place in listed))
        self.assertEqual([place["updated_utc"] for place in listed],
                         sorted((place["updated_utc"] for place in listed), reverse=True))
        places = {place["name"]: place["id"] for place in listed}
        self.assertEqual(set(places), {"one", "two"})
        self.assertEqual(get("messages?root=1")[0]["body"], "second")
        self.assertEqual(get(f"messages?root=1&place={places['one']}")[0]["body"], "first")
        # Equal versions in two inboxes would leave the first one's messages on screen.
        self.assertNotEqual(get("threads")["version"], get(f"threads?place={places['one']}")["version"])


if __name__ == "__main__":
    unittest.main()
