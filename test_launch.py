# SPDX-License-Identifier: MPL-2.0
"""Check one-click launch without opening a browser or touching the real desktop."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "modelogue/scripts"))
import dashboard
import launch


class LaunchTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        (self.home / ".modelogue").mkdir()
        for patch in (mock.patch.object(Path, "home", return_value=self.home),
                      mock.patch.object(launch.webbrowser, "open")):
            self.opened = patch.start()
            self.addCleanup(patch.stop)

    def serve(self):
        import sqlite3
        server, address = dashboard.dashboard(sqlite3.connect(":memory:", check_same_thread=False))
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        return server, address, worker

    def test_a_running_dashboard_is_reused(self):
        self.assertFalse(launch.reuse("inbox"))
        server, address, worker = self.serve()
        launch.share(address)
        self.assertTrue(launch.reuse("inbox"))
        self.opened.assert_called_once_with(address + "#inbox")
        for change in (dict(build="older"), dict(address="http://example.com/"), dict(address=None)):
            launch.record().write_text(json.dumps({"address": address, "build": launch.build(), **change}), encoding="utf-8")
            self.assertFalse(launch.reuse("inbox"), change)
        launch.share(address)
        server.shutdown()
        server.server_close()
        self.assertFalse(launch.reuse("inbox"))
        self.assertEqual(self.opened.call_count, 1)

    def test_an_older_dashboard_hands_over_its_port(self):
        import sqlite3
        self.assertFalse(launch.retire())
        server, address, worker = self.serve()
        port = server.server_port
        launch.share(address)
        self.assertFalse(launch.retire())  # The same version is reused instead.
        self.assertTrue(worker.is_alive())
        launch.record().write_text(json.dumps(dict(address=address, build="older")), encoding="utf-8")
        with self.assertRaises(HTTPError) as refused:  # Another site cannot stop it, even with a leaked address.
            urlopen(Request(address + "quit", b"null", {"Origin": "http://example.com"}), timeout=5)
        refused.exception.close()
        self.assertTrue(worker.is_alive())
        threading.Timer(0.5, lambda: (worker.join(5), server.server_close())).start()  # As main() does.
        self.assertTrue(launch.retire())
        newer, fresh = dashboard.dashboard(sqlite3.connect(":memory:", check_same_thread=False), port=port, patience=5)
        self.addCleanup(newer.server_close)
        self.assertEqual(newer.server_port, port)
        self.assertNotEqual(fresh, address)

    def test_a_dashboard_that_cannot_stop_is_left_alone(self):
        for address in ("http://127.0.0.1:9/x/", "http://example.com/x/", None):
            launch.record().write_text(json.dumps(dict(address=address, build="older")), encoding="utf-8")
            self.assertFalse(launch.retire(), address)

    def run_dashboard(self, *options):
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        return subprocess.Popen([sys.executable, launch.SCRIPT, *options], cwd=self.home, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")

    def test_stop_ends_a_dashboard_from_another_terminal(self):
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        subprocess.run([sys.executable, launch.SCRIPT.with_name("board.py"), "--me", "Claude | a", "send", "Claude | b", "Hi"],
                       cwd=self.home, env=env, check=True, capture_output=True)
        started = self.run_dashboard()
        self.addCleanup(lambda: started.poll() is None and started.kill())
        address = started.stdout.readline().strip()
        self.assertEqual(json.loads(launch.record().read_text(encoding="utf-8"))["address"], address)
        # A second one leaves the first where --open and --stop find it.
        second = self.run_dashboard()
        self.addCleanup(lambda: second.poll() is None and second.kill())
        second.stdout.readline()
        self.assertEqual(launch.running()["address"], address)
        self.assertEqual(self.run_dashboard("--stop").communicate(timeout=30)[0].strip(), "Stopped the dashboard")
        started.communicate(timeout=10)
        self.assertEqual(started.returncode, 0)
        self.assertIsNone(second.poll())
        second.kill()
        second.communicate()
        self.assertEqual(self.run_dashboard("--stop").communicate(timeout=30)[0].strip(), "No dashboard is running")

    def test_stop_reports_a_dashboard_that_refuses(self):
        server, address, worker = self.serve()
        launch.share(address)
        with mock.patch.object(launch, "leave", return_value=False), self.assertRaisesRegex(ValueError, "does not stop"):
            launch.stop()
        server.shutdown()

    def test_an_unused_dashboard_stops(self):
        server, address, worker = self.serve()
        launch.stop_when_unused(server, minutes=0.01, step=0.2)
        worker.join(5)
        self.assertFalse(worker.is_alive())

    @unittest.skipUnless(os.name == "nt" or sys.platform.startswith("linux"), "No shortcuts here")
    def test_shortcut(self):
        start = self.home / "it's 100% & $HOME"
        start.mkdir()
        with mock.patch.object(Path, "cwd", return_value=start):
            path = Path(launch.shortcut(self.home))
            self.assertTrue(path.is_file())
            self.assertEqual(launch.shortcut(self.home), str(path))  # Its own shortcut can be renewed.
        if os.name == "nt":
            script = "$l=(New-Object -ComObject WScript.Shell).CreateShortcut($env:LINK);$l.Arguments;$l.WorkingDirectory"
            shown = subprocess.run(["powershell.exe", "-NoProfile", "-Command", script], capture_output=True,
                                   encoding="utf-8", env=dict(os.environ, LINK=str(path))).stdout.splitlines()
            self.assertEqual(shown[0], f'"{launch.SCRIPT}" --open')
            self.assertEqual(Path(shown[1]).name, start.name)
        else:
            entry = path.read_text(encoding="utf-8")
            self.assertIn(f"Path={start}\n", entry)
            self.assertIn(f'"{launch.SCRIPT}" --open\n', entry)
            self.assertEqual(launch.quoted('a"b%$c'), r'"a\\"b%%\\$c"')
            path.write_text("[Desktop Entry]\nName=Other\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                launch.shortcut(self.home)

    def test_errors_are_shown(self):
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        result = subprocess.run([sys.executable, launch.SCRIPT, "--open"], cwd=self.home, env=env,
                                capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Run a Modelogue board command first", result.stderr)


if __name__ == "__main__":
    unittest.main()
