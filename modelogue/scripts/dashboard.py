# SPDX-License-Identifier: MPL-2.0
"""Read-only, loopback dashboard for the current user's Modelogue board."""
import json
import secrets
import sqlite3
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import mailboxes


def threads(db):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "messages" not in tables:
        return []
    reports = {}
    if "conversation_runs" in tables:
        for root, raw, stale in db.execute("""SELECT root_id, report,
                updated_utc < datetime('now','-3 minutes') FROM conversation_runs"""):
            report = json.loads(raw)
            if stale and report["stop"] == "running":
                report["stop"] = "interrupted"
                report["usage_complete"] = False
            reports[root] = report
    rows = db.execute("""
        WITH RECURSIVE chain(root, id) AS (
            SELECT id,id FROM messages WHERE reply_to IS NULL
            UNION ALL
            SELECT root,m.id FROM messages m JOIN chain c ON m.reply_to=c.id
        )
        SELECT root AS id, max(c.id) AS last_id, count(*) AS count, m.sender, m.recipient
        FROM chain c JOIN messages m ON m.id=c.root GROUP BY root ORDER BY last_id DESC""")
    items = [dict(row, report=reports.get(row["id"])) for row in rows]
    if "group_mail" in tables:
        groups = {}
        for root, member in db.execute("SELECT root_id, member FROM group_mail WHERE root_id=message_id"):
            groups.setdefault(root, []).append(member)
        for item in items:
            if item["id"] in groups:
                item["members"] = groups[item["id"]]
    return items


def messages(db, root, before=None, limit=100):
    rows = db.execute("""
        WITH RECURSIVE chain(id) AS (
            SELECT id FROM messages WHERE id=? AND reply_to IS NULL
            UNION ALL
            SELECT m.id FROM messages m JOIN chain c ON m.reply_to=c.id
        )
        SELECT * FROM messages WHERE id IN (
            SELECT id FROM chain WHERE (? IS NULL OR id < ?) ORDER BY id DESC LIMIT ?
        ) ORDER BY id""", (root, before, before, limit))
    return [dict(row) for row in rows]


def dashboard(db):
    prefix = "/" + secrets.token_urlsafe(24) + "/"
    lock = threading.Lock()
    assets = {"": ("dashboard.html", "text/html"), "style.css": ("style.css", "text/css"),
              "app.js": ("app.js", "text/javascript")}
    site = Path(__file__).resolve().parent.parent / "dashboard"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # The URL contains the local access key.

        def do_GET(self):
            url = urlsplit(self.path)
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}" or not url.path.startswith(prefix):
                self.send_error(404)
                return
            route = url.path[len(prefix):]
            mime = "application/json"
            if route in assets:
                name, mime = assets[route]
                data = (site / name).read_bytes()
            elif route in ("threads", "messages", "inboxes"):
                params = parse_qs(url.query)
                try:
                    with lock:
                        version = db.execute("PRAGMA data_version").fetchone()[0]
                        if route == "inboxes":
                            ready = db.execute("SELECT 1 FROM sqlite_master WHERE name='hidden_mail'").fetchone()
                            payload = mailboxes.directory(db) if ready else []
                        elif route == "threads":
                            # Running status also expires by time, without a SQLite write.
                            if params.get("since") == [str(version)]:
                                self.send_response(204)
                                self.end_headers()
                                return
                            items = threads(db)
                            if any((t["report"] or {}).get("stop") == "running" for t in items):
                                version = f"{version}-running"
                            payload = dict(version=version, threads=items)
                        else:
                            before = int(params["before"][0]) if "before" in params else None
                            payload = messages(db, int(params["root"][0]), before, 3)
                    data = json.dumps(payload).encode()
                except (KeyError, ValueError, OverflowError):
                    self.send_error(400)
                    return
                except sqlite3.Error:
                    self.send_error(503)
                    return
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                             "base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    return server, f"http://127.0.0.1:{server.server_port}{prefix}"


if __name__ == "__main__":
    path = Path.home() / ".modelogue/board.sqlite3"
    if not path.is_file():
        raise SystemExit("Run a Modelogue board command first to create the local database.")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, check_same_thread=False)) as db:
        db.row_factory = sqlite3.Row
        server, address = dashboard(db)
        with server:
            print(address, flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
