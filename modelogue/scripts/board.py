# SPDX-License-Identifier: MPL-2.0
"""On-demand local inboxes for named agent sessions."""
import argparse
import json
import sqlite3
import subprocess
import sys
from contextlib import closing, nullcontext
from pathlib import Path

from delivery import notify, wait_for_mail, wake_lock


def address(value):
    parts = [part.strip() for part in value.split("|")]
    if len(parts) > 2 or not value.isprintable() or not all(parts):
        raise argparse.ArgumentTypeError("Expected Model or Model | Session")
    return " | ".join(parts)


def cursor_id(value):
    number = int(value)
    if not 0 <= number < 2**63:
        raise argparse.ArgumentTypeError("Expected a nonnegative SQLite message ID")
    return number


def message_id(value):
    number = cursor_id(value)
    if number == 0:
        raise argparse.ArgumentTypeError("Expected a positive SQLite message ID")
    return number


def render(result, compact):
    if not compact or not result:
        return json.dumps(result)
    fields = ["id", "sender", "recipient", "reply_to", "handled_by", "body"]
    rows = [[message[key] for key in fields] for message in result]
    return json.dumps([fields, *rows], ensure_ascii=False, separators=(",", ":"))


def load_tokenizer():
    try:
        import tiktoken
    except ImportError as error:
        raise ValueError("Token counts require tiktoken. Install with python -m pip install tiktoken") from error
    try:
        return tiktoken.get_encoding("o200k_base")
    except Exception as error:
        raise ValueError("Cannot load o200k_base. Check the tokenizer cache or network.") from error


def history(db, args, inboxes):
    query = """SELECT * FROM messages WHERE
        (sender = :me COLLATE NOCASE OR
         (recipient IN (:me, :model) AND
          (handled_by IS NULL OR handled_by = :me COLLATE NOCASE)))"""
    if args.peer:
        query += """ AND (
            (sender = :me COLLATE NOCASE AND
             (recipient = :peer OR handled_by = :peer COLLATE NOCASE)) OR
            (sender = :peer COLLATE NOCASE AND recipient IN (:me, :model)))"""
    if args.before is not None:
        query += " AND id < :before"
    if args.track_peer:
        # An old shared message can enter this view when a named peer claims it.
        db.execute("""CREATE TABLE IF NOT EXISTS peer_reads (
            address TEXT COLLATE NOCASE NOT NULL, peer TEXT COLLATE NOCASE NOT NULL,
            message_id INTEGER NOT NULL, PRIMARY KEY(address, peer, message_id)) WITHOUT ROWID""")
        query += """ AND NOT EXISTS (SELECT 1 FROM peer_reads
            WHERE address = :me AND peer = :peer AND message_id = messages.id)"""
    elif args.after is not None:
        query += " AND id > :after"
    forward = args.new or args.after is not None
    query += " ORDER BY id LIMIT :limit" if forward else " ORDER BY id DESC LIMIT :limit"
    rows = db.execute(query, dict(vars(args), model=inboxes[1])).fetchall()
    if not forward:
        rows.reverse()
    return [dict(row) for row in rows]


def run(db, args):
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY, sent_utc TEXT DEFAULT CURRENT_TIMESTAMP,
        sender TEXT NOT NULL, recipient TEXT NOT NULL COLLATE NOCASE,
        body TEXT NOT NULL, reply_to INTEGER REFERENCES messages(id), handled_by TEXT
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS inbox ON messages(recipient, handled_by, id)")
    db.execute("CREATE INDEX IF NOT EXISTS replies ON messages(reply_to)")
    db.execute("CREATE INDEX IF NOT EXISTS sent ON messages(sender COLLATE NOCASE, id)")
    db.execute("""CREATE TABLE IF NOT EXISTS sessions (
        address TEXT PRIMARY KEY COLLATE NOCASE, last_seen_utc TEXT NOT NULL,
        offline INTEGER NOT NULL)""")
    db.execute("""INSERT INTO sessions VALUES (?, CURRENT_TIMESTAMP, ?)
        ON CONFLICT(address) DO UPDATE SET
        last_seen_utc = excluded.last_seen_utc, offline = excluded.offline""",
        (args.me, args.action == "leave"))
    if args.action == "leave":
        return {"address": args.me, "status": "offline"}
    if args.action == "sessions":
        return [dict(row) for row in db.execute("""
            SELECT address, last_seen_utc, CASE
                WHEN offline THEN 'offline'
                WHEN last_seen_utc >= datetime('now', '-5 minutes') THEN 'recent'
                ELSE 'idle' END AS status
            FROM sessions ORDER BY last_seen_utc DESC, address""")]
    inboxes = (args.me, args.me.split(" | ")[0])
    args.track_peer = args.new and args.action == "history" and "|" in (args.peer or "")
    if args.new and not args.track_peer:
        db.execute("""CREATE TABLE IF NOT EXISTS checkpoints (
            address TEXT COLLATE NOCASE NOT NULL, action TEXT NOT NULL,
            peer TEXT COLLATE NOCASE NOT NULL, last_id INTEGER NOT NULL,
            PRIMARY KEY (address, action, peer))""")
        saved = db.execute("""SELECT last_id FROM checkpoints
            WHERE address = ? AND action = ? AND peer = ?""",
            (args.me, args.action, args.peer or "")).fetchone()
        args.after = saved[0] if saved else 0
    if args.action == "history":
        return history(db, args, inboxes)
    if args.action == "wake":
        return [dict(row) for row in db.execute("""
            SELECT * FROM messages WHERE recipient = ? AND sender = ? COLLATE NOCASE
            AND handled_by IS NULL AND id > ? ORDER BY id LIMIT 1""",
            (args.me, args.peer, args.after))]
    if args.action == "inbox":
        return [dict(row) for row in db.execute("""
            SELECT * FROM messages WHERE recipient IN (?, ?) AND handled_by IS NULL
            AND id > ? ORDER BY id LIMIT ?""", (*inboxes, args.after or 0, args.limit))]

    if args.action != "ack" and not args.body.strip():
        raise ValueError("Empty message")
    if args.action in ("reply", "ack"):
        # Claim and reply in one transaction so two sessions cannot both win.
        changed = db.execute("""
            UPDATE messages SET handled_by = ?
            WHERE id = ? AND recipient IN (?, ?)
            AND (handled_by IS NULL OR handled_by = ? COLLATE NOCASE)
            """, (args.me, args.id, *inboxes, args.me))
        if not changed.rowcount:
            raise ValueError("Message missing, addressed elsewhere or claimed by another session")
        if args.action == "ack":
            return {"id": args.id, "handled_by": args.me}
        args.to = db.execute("SELECT sender FROM messages WHERE id = ?", (args.id,)).fetchone()[0]
    sent = db.execute("""
        INSERT INTO messages(sender, recipient, body, reply_to) VALUES (?, ?, ?, ?)
        """, (args.me, args.to, args.body, getattr(args, "id", None)))
    return {"queued": sent.lastrowid, "from": args.me, "to": args.to}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.set_defaults(tokens=False, max_tokens=None, compact=False, new=False, peer=None, wait=None)
    parser.add_argument("--me", required=True, type=address)
    actions = parser.add_subparsers(dest="action", required=True)
    inbox = actions.add_parser("inbox")
    chat = actions.add_parser("converse", help="Run a bounded Claude and Codex discussion")
    chat.add_argument("--with", dest="peer", required=True, type=address)
    chat.add_argument("--turns", required=True, type=int, help="Maximum total model calls")
    chat.add_argument("--budget", required=True, type=int, help="Total o200k_base message tokens including task")
    chat.add_argument("--usage-limit", type=int, help="Stop between turns at this reported provider usage")
    chat.add_argument("task")
    wake = actions.add_parser("wake", help="Run one local command with a direct message on stdin")
    wake.add_argument("--from", dest="peer", required=True, type=address)
    wake.add_argument("command", nargs=argparse.REMAINDER, help="-- executable [arguments...]")
    wake.set_defaults(new=True)
    for command in (inbox, wake):
        command.add_argument("--wait", type=int, required=command is wake,
                             help="Wait up to 1-86400 seconds for matching mail")
    actions.add_parser("sessions", help="List known callers and last activity")
    actions.add_parser("leave", help="Mark this address offline until its next command")
    past = actions.add_parser("history", help="Read recent sent and received messages")
    past.add_argument("--with", dest="peer", type=address, help="Exact peer address")
    for command in (past, inbox):
        page = command.add_mutually_exclusive_group()
        page.add_argument("--new", action="store_true", help="Continue from this view's saved checkpoint")
        page.add_argument("--after", type=cursor_id, help="Read forward after ID without saving progress")
        if command is past:
            page.add_argument("--before", type=message_id, help="Only IDs below this message ID")
        command.add_argument("--limit", type=int, default=3, help="Page size (1-100, default 3)")
        command.add_argument("--compact", action="store_true", help="JSON rows with one header, no timestamps")
    send = actions.add_parser("send")
    send.add_argument("to", type=address)
    send.add_argument("body")
    actions.add_parser("ack").add_argument("id", type=message_id)
    reply = actions.add_parser("reply")
    reply.add_argument("id", type=message_id)
    reply.add_argument("body")
    for command in (send, reply):
        command.add_argument("--max-tokens", type=int, help="Reject longer bodies before sending")
    for command in (send, reply, inbox, past):
        command.add_argument("--tokens", action="store_true", help="Report o200k_base body or page tokens on stderr")
    args = parser.parse_args()
    if args.action == "converse":
        agents = {name.split(" | ")[0].lower() for name in (args.me, args.peer) if "|" in name}
        if agents != {"claude", "codex"}:
            parser.error("converse requires named Claude and Codex addresses")
        if not args.task.strip() or args.turns < 1 or args.budget < 1 or (
                args.usage_limit is not None and args.usage_limit < 1):
            parser.error("Provide a nonempty task and positive conversation limits")
    if args.wait is not None and not 1 <= args.wait <= 86400:
        parser.error("--wait must be between 1 and 86400 seconds")
    if args.action == "wake":
        if "|" not in args.me or "|" not in args.peer:
            parser.error("wake requires named --me and --from addresses")
        if len(args.command) < 2 or args.command[0] != "--":
            parser.error("wake needs -- followed by a local command")
    if args.action in ("history", "inbox") and not 1 <= args.limit <= 100:
        parser.error("--limit must be between 1 and 100")
    if args.max_tokens is not None and args.max_tokens < 1:
        parser.error("--max-tokens must be positive")
    folder = Path.home() / ".modelogue"
    try:
        if args.action == "converse":
            from conversation import converse
            encoding = load_tokenizer()
            folder.mkdir(mode=0o700, exist_ok=True)
            with closing(sqlite3.connect(folder / "board.sqlite3")) as db:
                report = converse(db, args, encoding, run)
            print(json.dumps(report))
            if report["stop"] == "error":
                raise SystemExit(1)
            return
        tokenizer = load_tokenizer() if args.tokens or args.max_tokens else None
        if tokenizer and args.action in ("send", "reply"):
            size = len(tokenizer.encode_ordinary(args.body))
            if args.max_tokens is not None and size > args.max_tokens:
                parser.error(f"Body is {size} o200k_base tokens, limit {args.max_tokens}. Nothing sent.")
            if args.tokens:
                print(f"body_tokens={size} encoding=o200k_base", file=sys.stderr)
        folder.mkdir(mode=0o700, exist_ok=True)
        guard = wake_lock(folder, args.me, args.peer) if args.action == "wake" else nullcontext()
        with guard, closing(sqlite3.connect(folder / "board.sqlite3")) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS listeners (
                port INTEGER PRIMARY KEY CHECK (port BETWEEN 1 AND 65535),
                address TEXT COLLATE NOCASE NOT NULL, model TEXT COLLATE NOCASE,
                expires REAL NOT NULL)""")
            if args.wait:
                result = wait_for_mail(db, args, run)
            else:
                with db:
                    result = run(db, args)
            if args.action in ("send", "reply"):
                notify(db, args.to)
            output = render(result, args.compact)
            if args.action in ("history", "inbox") and args.tokens:
                size = len(tokenizer.encode_ordinary(output))
                print(f"page_tokens={size} encoding=o200k_base", file=sys.stderr)
            if args.compact:
                sys.stdout.reconfigure(encoding="utf-8")
            if args.action == "wake" and result:
                # The local operator chooses argv. Only stdin contains peer data.
                child = subprocess.run(args.command[1:], input=json.dumps(result[0]).encode())
                if child.returncode:
                    raise SystemExit(child.returncode)
            else:
                print(output, flush=True)
            if args.new and args.track_peer and result:
                with db:
                    db.executemany("INSERT OR IGNORE INTO peer_reads VALUES (?, ?, ?)",
                                   [(args.me, args.peer, row["id"]) for row in result])
            elif args.new and result:
                # Failed output can be retried. An older concurrent reader cannot rewind progress.
                with db:
                    db.execute("""INSERT INTO checkpoints VALUES (?, ?, ?, ?)
                        ON CONFLICT(address, action, peer) DO UPDATE SET
                        last_id = max(last_id, excluded.last_id)""",
                        (args.me, args.action, args.peer or "", result[-1]["id"]))
    except (ValueError, OSError, sqlite3.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
