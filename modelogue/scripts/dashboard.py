# SPDX-License-Identifier: MPL-2.0
"""Loopback dashboard for every Modelogue inbox of the current user. It never changes mail."""
import argparse
import json
import os
import secrets
import sqlite3
import sys
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import launch
import mailboxes
import posh
import scopes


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
        SELECT t.root AS id, last_id, last.sent_utc AS updated_utc, count, pending, m.sender, m.recipient,
            last.sender AS last_sender, substr(last.body, 1, 300) AS preview
        FROM (SELECT root, max(id) AS last_id, count(*) AS count,
                sum((SELECT handled_by IS NULL FROM messages WHERE id=chain.id)) AS pending FROM chain GROUP BY root) t
        JOIN messages m ON m.id=t.root JOIN messages last ON last.id=last_id ORDER BY last_id DESC""")
    items = [dict(row, preview=" ".join(row["preview"].split())[:160], report=reports.get(row["id"])) for row in rows]
    if "group_mail" in tables:
        groups = {}
        for root, member in db.execute("SELECT root_id, member FROM group_mail WHERE root_id=message_id"):
            groups.setdefault(root, []).append(member)
        for item in items:
            if item["id"] in groups:
                item["members"] = groups[item["id"]]
    if "views" in tables:
        shown = dict(db.execute("""WITH RECURSIVE chain(root, id) AS (
            SELECT id,id FROM messages WHERE reply_to IS NULL
            UNION ALL SELECT root,m.id FROM messages m JOIN chain c ON m.reply_to=c.id
        ) SELECT root, count(*) FROM chain JOIN views ON message_id=id
            WHERE (SELECT handled_by IS NULL FROM messages WHERE id=message_id) GROUP BY root"""))
        for item in items:
            if item["id"] in shown:
                item["shown"] = shown[item["id"]]
    if "run_usage" in tables:
        used = {}
        for root, raw in db.execute("""WITH RECURSIVE chain(root, id) AS (
                SELECT id,id FROM messages WHERE reply_to IS NULL
                UNION ALL SELECT root,m.id FROM messages m JOIN chain c ON m.reply_to=c.id
            ) SELECT root, usage FROM chain JOIN run_usage ON message_id=id"""):
            total = used.setdefault(root, dict(input=0, cache_read=0, cache_write=0, output=0, answers=0))
            for name, count in dict(json.loads(raw), answers=1).items():
                total[name] += count
        for item in items:
            if item["id"] in used:
                item["usage"] = used[item["id"]]
    waiting = unanswered(db, tables)
    for item in items:
        item["waiting"] = waiting.get(item["id"])
    return items


def unanswered(db, tables):
    """Return since when, and for whom, each conversation waits for an answer.

    Assistants often answer with a new message instead of a reply, and leave the question unhandled. So direct mail
    stops waiting once its recipient sends the other side something new. A reply names the message it answers, and
    settles only that one. Group mail stops waiting for a member who writes in the same conversation."""
    renamed = {old.lower(): new.lower() for old, new in db.execute("SELECT old, new FROM renames")} \
        if "renames" in tables else {}
    hidden = {(address.lower(), number) for address, number in db.execute("SELECT address, message_id FROM hidden_mail")} \
        if "hidden_mail" in tables else set()

    def now(name):
        name = name.lower()
        while name in renamed:
            name = renamed[name]
        return name

    group = {}
    if "group_mail" in tables:
        for number, member, handled in db.execute("SELECT message_id, member, handled FROM group_mail"):
            group.setdefault(number, []).append((member, handled))
    parents, sent, wrote, pending = {}, {}, {}, []
    for number, parent, sender, recipient, handled, when in db.execute(
            "SELECT id, reply_to, sender, recipient, handled_by, sent_utc FROM messages ORDER BY id"):
        root = parents[number] = parents.get(parent, parent) or number
        me = now(sender)
        if number in group:
            wrote[root, me] = number
            pending += [(root, number, me, member, when, parent) for member, done in group[number]
                        if not done and now(member) != me]
            continue
        if not parent:
            to = now(recipient)
            # A client name alone is a shared inbox, which any session of that client answers.
            sent[me, to] = sent[me.split(" | ")[0], to] = number
        if handled is None:
            pending.append((root, number, me, recipient, when, parent))
    found = {}
    for root, number, sender, address, when, parent in pending:
        after = wrote.get((root, now(address))) if number in group else sent.get((now(address), sender))
        if (after or 0) > number or (address.lower(), number) in hidden:
            continue
        item = found.get(root)
        # A reply nobody acknowledged matters less than a question nobody answered.
        if not item or item["reply"] and not parent:
            item = found[root] = dict(since=when, on=[], reply=bool(parent))
        if item["reply"] == bool(parent) and address not in item["on"]:
            item["on"].append(address)
    return found


def search(db, text, limit=500):
    """Return the newest matching message of each conversation, with the words around the match."""
    if not text.strip() or not db.execute("SELECT 1 FROM sqlite_master WHERE name='messages'").fetchone():
        return {}
    # A plain scan ignores letter case in every language, which LIKE does not.
    wanted, found = text.strip().casefold(), {}
    parents = dict(db.execute("SELECT id, reply_to FROM messages"))
    for number, body in db.execute("SELECT id, body FROM messages ORDER BY id DESC"):
        at = body.casefold().find(wanted)
        if at < 0:
            continue
        root = number
        while parents.get(root):
            root = parents[root]
        if root not in found:
            start = max(0, at - 30)
            found[root] = dict(id=number, text=("…" if start else "") + " ".join(body[start:at + 120].split()))
            if len(found) == limit:
                break
    return found


def messages(db, root, before=None, limit=100, start=None):
    """Return a page of a conversation. With start, include everything from that message on."""
    rows = db.execute("""
        WITH RECURSIVE chain(id) AS (
            SELECT id FROM messages WHERE id=? AND reply_to IS NULL
            UNION ALL
            SELECT m.id FROM messages m JOIN chain c ON m.reply_to=c.id
        )
        SELECT * FROM messages WHERE id IN (
            SELECT id FROM chain WHERE (? IS NULL OR id < ?) ORDER BY id DESC
            LIMIT CASE WHEN ? < 0 THEN -1 ELSE max(?, (SELECT min(count(*), 500) FROM chain WHERE id >= ?)) END
        ) ORDER BY id""", (root, before, before, limit, limit, start))
    items = [dict(row) for row in rows]
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='views'").fetchone():
        for item in items:
            mailboxes.add_views(db, item["sender"], [item])
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='via'").fetchone():
        mailboxes.add_via(db, items)
    return items


def export(db, root):
    """Return a whole conversation as Markdown."""
    items = messages(db, root, limit=-1)
    if not items:
        raise ValueError("Unknown conversation")
    parts = [f"# Conversation #{root}"]
    for item in items:
        reply = f", reply to #{item['reply_to']}" if item["reply_to"] else ""
        # Quoting every line keeps a message from passing for the heading of another one.
        # Only these end a line in Markdown, so nothing else in the text changes.
        lines = item["body"].replace("\r\n", "\n").replace("\r", "\n").split("\n")
        body = "\n".join(f"> {line}" if line else ">" for line in lines)
        parts.append(f"## {item['sender']} to {item['recipient']}\n\n#{item['id']}{reply}, {item['sent_utc']} UTC\n\n{body}")
    return "\n\n".join(parts) + "\n"


def connect(folder):
    db = sqlite3.connect((folder / "board.sqlite3").as_uri() + "?mode=ro", uri=True, check_same_thread=False)
    db.row_factory = sqlite3.Row
    return db


GROUPS = ("day", "session", "none")


class Notes:
    """The reader's choices and the newest message seen in each conversation, kept beside the inboxes."""

    def __init__(self, path=None):
        self.path, self.data = path, {}

    def load(self):
        if self.path:
            try:
                self.data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self.data = {}  # Losing these marks only shows conversations as unread again.
        if not isinstance(self.data, dict):
            self.data = {}
        return self.data

    def save(self):
        if self.path:
            draft = self.path.with_name(f"{self.path.stem}.{os.getpid()}.tmp")
            draft.write_text(json.dumps(self.data) + "\n", encoding="utf-8")
            os.replace(draft, self.path)

    def theme(self):
        return "light" if self.load().get("theme") == "light" else "dark"

    def choose(self, theme):
        if theme not in ("dark", "light"):
            raise ValueError("Unknown theme")
        self.load()["theme"] = theme
        self.save()

    def group(self):
        name = self.load().get("group")
        return name if name in GROUPS else GROUPS[0]

    def arrange(self, name):
        if name not in GROUPS:
            raise ValueError("Unknown grouping")
        self.load()["group"] = name
        self.save()

    def colors(self):
        """Return the chosen Oh My Posh theme, or an empty name for the built-in colors."""
        name = self.load().get("colors")
        return name if isinstance(name, str) else ""

    def paint(self, name):
        if not isinstance(name, str):
            raise ValueError("Expected a theme name")
        if name:
            posh.stylesheet(posh.read(posh.available()[name]))  # Refuse a theme that cannot be used.
        self.load()["colors"] = name
        self.save()

    def stylesheet(self):
        try:
            return posh.stylesheet(posh.read(posh.available()[self.colors()]))
        except (KeyError, ValueError, OSError):
            return ""  # Built-in colors, or a theme that was removed or damaged since.

    def seen(self, place):
        places = self.load().get("seen")
        marks = places.get(place or "") if isinstance(places, dict) else None
        return {root: last for root, last in marks.items() if type(last) is int} if isinstance(marks, dict) else {}

    def flagged(self, kind, place):
        """Return the pinned or muted conversations of an inbox."""
        places = self.load().get(kind)
        marked = places.get(place or "") if isinstance(places, dict) else None
        return {root for root in marked if type(root) is int} if isinstance(marked, list) else set()

    def port(self):
        """Return the port to use again. Browsers tie permission for notifications to it."""
        port = self.load().get("port")
        return port if type(port) is int and 1024 <= port <= 65535 else 0

    def keep(self, port):
        if not self.port():
            self.data["port"] = port
            self.save()

    def inboxes(self, kind):
        """Return the inboxes that are muted (quiet) or send desktop notifications (notify)."""
        places = self.load().get(kind)
        return {name for name in places if isinstance(name, str)} if isinstance(places, list) else set()

    def alert(self, place, mode):
        """Choose whether an inbox counts unread mail, also sends notifications, or is muted."""
        if mode not in ("count", "notify", "quiet"):
            raise ValueError("Unknown mode")
        chosen = {kind: self.inboxes(kind) - {place or ""} for kind in ("notify", "quiet")}
        if mode in chosen:
            chosen[mode].add(place or "")
        self.data.update({kind: sorted(names) for kind, names in chosen.items()})
        self.save()

    def flag(self, place, change):
        """Pin or mute one conversation."""
        if not isinstance(change, dict) or set(change) != {"id", "kind", "on"} or type(change["on"]) is not bool:
            raise ValueError("Expected id, kind and on")
        root, kind = change["id"], change["kind"]
        if type(root) is not int or kind not in ("pinned", "muted"):
            raise ValueError("Unknown mark")
        marked = self.flagged(kind, place)
        (marked.add if change["on"] else marked.discard)(root)
        if not isinstance(self.data.get(kind), dict):
            self.data[kind] = {}
        self.data[kind][place or ""] = sorted(marked)
        self.save()

    def look(self, place, marks):
        if not isinstance(marks, dict) or not all(
                root.isdecimal() and type(last) is int and last >= 0 for root, last in marks.items()):
            raise ValueError("Expected conversation IDs with their newest message ID")
        known = self.seen(place)
        known.update({root: max(last, known.get(root, 0)) for root, last in marks.items()})
        if not isinstance(self.data.get("seen"), dict):
            self.data["seen"] = {}
        self.data["seen"][place or ""] = known
        self.save()


def fresh(item, seen, muted):
    return item["last_id"] > seen.get(str(item["id"]), 0) and item["id"] not in muted


def activity(folder, seen, muted=(), mode="count"):
    """Return when an inbox last received mail, how many conversations have unseen messages and the newest of those."""
    try:
        with closing(connect(folder)) as db:
            items = threads(db)
    except (sqlite3.Error, ValueError):
        return dict(updated_utc=None, unread=0, newest=0, mode=mode)
    new = [] if mode == "quiet" else [item["last_id"] for item in items if fresh(item, seen, muted)]
    return dict(updated_utc=items[0]["updated_utc"] if items else None, unread=len(new),
                newest=max(new, default=0), mode=mode)


def boards(start=None):
    """Return a connection to the inbox for this folder, or the latest one used, and its identifier."""
    places = scopes.everywhere()
    if not places:
        return None, None
    current = scopes.resolve(start=start).folder
    chosen = next((item for item in places if item.folder == current), None) or max(
        places, key=lambda item: (item.folder / "board.sqlite3").stat().st_mtime)
    return connect(chosen.folder), chosen.folder.name


def dashboard(db, opened=None, notes=None, port=0, patience=0):
    """Serve db first. Other inboxes open when the reader selects them. Reading marks are kept in notes.

    Wait up to patience seconds for the port, then use another one."""
    notes = Notes(notes)
    connections = {opened: db}
    prefix = "/" + secrets.token_urlsafe(24) + "/"
    lock = threading.Lock()
    site = Path(__file__).resolve().parent.parent / "dashboard"
    # Read once, so updating Modelogue cannot give an open dashboard a newer page than its server.
    assets = {route: ((site / name).read_bytes(), mime) for route, name, mime in (
        ("", "dashboard.html", "text/html"), ("style.css", "style.css", "text/css"),
        ("app.js", "app.js", "text/javascript"), ("format.js", "format.js", "text/javascript"), ("icon.ico", "icon.ico", "image/x-icon"))}

    class Server(ThreadingHTTPServer):
        used, ready = True, False
        # Never share the port with another program. On Windows, reusing an address would allow that.
        allow_reuse_address = os.name != "nt"
        allow_reuse_port = False

        def server_close(self):
            super().server_close()
            if self.ready:  # Failing to get a port also ends here, and the next try needs the database.
                with lock:
                    for connection in connections.values():
                        connection.close()

    class Handler(BaseHTTPRequestHandler):
        timeout = 30

        def log_message(self, *args):
            pass  # The URL contains the local access key.

        def allowed(self, url):
            valid = self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}" and url.path.startswith(prefix)
            self.server.used = self.server.used or valid
            return valid

        def do_POST(self):
            """Save the reader's own marks. Nothing here can change mail."""
            url = urlsplit(self.path)
            route = url.path[len(prefix):]
            try:
                size = int(self.headers.get("Content-Length", 0))
            except ValueError:
                size = 0
            # Take the body even if it is refused. Windows can otherwise drop the connection before the answer arrives.
            sent = self.rfile.read(size) if 0 < size <= 1_000_000 else b""
            # Browsers always send Origin with a POST, so another site cannot use a leaked address.
            if (not self.allowed(url) or self.headers.get("Origin") != f"http://{self.headers.get('Host')}"
                    or route not in ("seen", "flag", "alert", "group", "theme", "colors", "quit")):
                self.send_error(404)
                return
            if route == "quit":  # A newer dashboard takes over.
                self.send_response(204)
                self.end_headers()
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            try:
                body = json.loads(sent)
                with lock:
                    if route == "theme":
                        notes.choose(body)
                    elif route == "group":
                        notes.arrange(body)
                    elif route == "colors":
                        notes.paint(body)
                    else:
                        name = parse_qs(url.query).get("place", [opened])[0]
                        if name != opened and name not in {item.folder.name for item in scopes.everywhere()}:
                            raise ValueError("Unknown inbox")
                        dict(seen=notes.look, flag=notes.flag, alert=notes.alert)[route](name, body)
            except (KeyError, ValueError):
                self.send_error(400)
                return
            except OSError:
                self.send_error(503)
                return
            self.send_response(204)
            self.end_headers()

        def do_GET(self):
            url = urlsplit(self.path)
            if not self.allowed(url):
                self.send_error(404)
                return
            route = url.path[len(prefix):]
            mime = "application/json"
            if route in assets:
                data, mime = assets[route]
                if not route:  # Send the chosen theme with the page, so it does not flash.
                    with lock:
                        data = data.replace(b'data-theme="dark"', f'data-theme="{notes.theme()}"'.encode())
                        data = data.replace(b'data-group="day"', f'data-group="{notes.group()}"'.encode())
            elif route == "theme.css":
                mime = "text/css"
                with lock:
                    data = notes.stylesheet().encode()
            elif route == "themes":
                with lock:
                    data = json.dumps(dict(names=sorted(posh.available(), key=str.lower), chosen=notes.colors())).encode()
            elif route in ("threads", "messages", "inboxes", "places", "search", "export"):
                params = parse_qs(url.query)
                try:
                    with lock:
                        places = {item.folder.name: item for item in scopes.everywhere()} if opened else {}
                        name = params.get("place", [opened])[0]
                        if name not in connections:
                            connections[name] = connect(places[name].folder)
                        db = connections[name]
                        version = f"{name}:{db.execute('PRAGMA data_version').fetchone()[0]}"
                        if route == "inboxes":
                            ready = db.execute("SELECT 1 FROM sqlite_master WHERE name='hidden_mail'").fetchone()
                            payload = mailboxes.directory(db) if ready else []
                        elif route == "places":
                            modes = {key: mode for mode in ("notify", "quiet") for key in notes.inboxes(mode)}
                            payload = [dict(id=key, name=item.name, scope=item.scope, detail=item.detail,
                                            open=key == opened,
                                            **activity(item.folder, notes.seen(key), notes.flagged("muted", key),
                                                       modes.get(key, "count")))
                                       for key, item in places.items()]
                            payload.sort(key=lambda item: item["updated_utc"] or "", reverse=True)
                        elif route == "threads":
                            # Running status also expires by time, without a SQLite write.
                            seen = notes.seen(name)
                            pinned, muted = notes.flagged("pinned", name), notes.flagged("muted", name)
                            version += f"-{hash((frozenset(seen.items()), frozenset(pinned), frozenset(muted)))}"
                            if params.get("since") == [version]:
                                self.send_response(204)
                                self.end_headers()
                                return
                            items = threads(db)
                            if any((t["report"] or {}).get("stop") == "running" for t in items):
                                version = f"{version}-running"
                            for item in items:
                                item["seen"] = seen.get(str(item["id"]), 0)
                                item["unread"] = item["last_id"] > item["seen"]
                                item["pinned"], item["muted"] = item["id"] in pinned, item["id"] in muted
                            payload = dict(version=version, threads=items)
                        elif route == "search":
                            payload = search(db, params.get("q", [""])[0])
                        elif route == "export":
                            payload = export(db, int(params["root"][0]))
                        else:
                            before = int(params["before"][0]) if "before" in params else None
                            start = int(params["from"][0]) if "from" in params else None
                            payload = messages(db, int(params["root"][0]), before, 3 if before is None else 20, start)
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
            self.send_header("Content-Type", mime if mime.startswith("image/") else mime + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                             "base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    end = time.monotonic() + patience
    while True:
        try:
            server = Server(("127.0.0.1", port), Handler)
            break
        except OSError:  # Something else uses that port now.
            if time.monotonic() >= end:
                server = Server(("127.0.0.1", 0), Handler)
                break
            time.sleep(0.1)
    server.ready = True
    return server, f"http://127.0.0.1:{server.server_port}{prefix}"


def main():
    parser = argparse.ArgumentParser(description="Read Modelogue conversations in your browser. Stops an hour after its "
                                                 "last page is closed.")
    parser.add_argument("--open", action="store_true",
                        help="Open the browser, reusing a dashboard that is already running")
    parser.add_argument("--stop", action="store_true", help="Stop the dashboard that is running, then exit")
    parser.add_argument("--shortcut", action="store_true", help="Add a desktop shortcut for --open, then exit")
    args = parser.parse_args()
    try:
        if args.shortcut:
            print(f"Created {launch.shortcut()}")
            return
        if args.stop:
            print(launch.stop())
            return
        board, opened = boards()
        if not board:
            raise ValueError("Run a Modelogue board command first to create the local database.")
    except (ValueError, OSError) as error:
        launch.fail(str(error))
    address = launch.reuse(opened)
    if address:
        board.close()
        if sys.stdout:
            print(address)
        if args.open:
            launch.show(address)
        return
    notes = Notes(scopes.home() / "dashboard.json")
    server, address = dashboard(board, opened, notes.path, notes.port(), 5 if launch.retire() else 0)
    with server:
        try:
            launch.share(address)
            notes.keep(server.server_port)
        except OSError:  # Reading works in a sandbox too, but the next start cannot find this dashboard.
            pass
        if sys.stdout:  # A shortcut starts without a terminal.
            print(address, flush=True)
        if args.open:
            launch.show(f"{address}#{opened}")
        threading.Thread(target=launch.stop_when_unused, args=(server,), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
