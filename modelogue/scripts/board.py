"""On-demand local inboxes for named agent sessions."""
import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path


def address(value):
    parts = [part.strip() for part in value.split("|")]
    if len(parts) > 2 or not value.isprintable() or not all(parts):
        raise argparse.ArgumentTypeError("Expected Model or Model | Session")
    return " | ".join(parts)


def message_id(value):
    number = int(value)
    if not 1 <= number < 2**63:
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
    query += " ORDER BY id DESC LIMIT :limit"
    rows = db.execute(query, dict(vars(args), model=inboxes[1])).fetchall()
    return [dict(row) for row in reversed(rows)]


def run(db, args):
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY, sent_utc TEXT DEFAULT CURRENT_TIMESTAMP,
        sender TEXT NOT NULL, recipient TEXT NOT NULL COLLATE NOCASE,
        body TEXT NOT NULL, reply_to INTEGER REFERENCES messages(id), handled_by TEXT
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS inbox ON messages(recipient, handled_by, id)")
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
    if args.action == "history":
        return history(db, args, inboxes)
    if args.action == "inbox":
        return [dict(row) for row in db.execute("""
            SELECT * FROM messages WHERE recipient IN (?, ?) AND handled_by IS NULL
            ORDER BY id LIMIT ?""", (*inboxes, args.limit))]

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
    parser.set_defaults(tokens=False, max_tokens=None, compact=False)
    parser.add_argument("--me", required=True, type=address)
    actions = parser.add_subparsers(dest="action", required=True)
    inbox = actions.add_parser("inbox")
    actions.add_parser("sessions", help="List known callers and last activity")
    actions.add_parser("leave", help="Mark this address offline until its next command")
    past = actions.add_parser("history", help="Read recent sent and received messages")
    past.add_argument("--with", dest="peer", type=address, help="Exact peer address")
    past.add_argument("--before", type=message_id, help="Only IDs below this message ID")
    for command in (past, inbox):
        command.add_argument("--limit", type=int, default=20, help="Page size (1-100, default 20)")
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
    if args.action in ("history", "inbox") and not 1 <= args.limit <= 100:
        parser.error("--limit must be between 1 and 100")
    if args.max_tokens is not None and args.max_tokens < 1:
        parser.error("--max-tokens must be positive")
    folder = Path.home() / ".modelogue"
    try:
        tokenizer = load_tokenizer() if args.tokens or args.max_tokens else None
        if tokenizer and args.action in ("send", "reply"):
            size = len(tokenizer.encode_ordinary(args.body))
            if args.max_tokens is not None and size > args.max_tokens:
                parser.error(f"Body is {size} o200k_base tokens, limit {args.max_tokens}. Nothing sent.")
            if args.tokens:
                print(f"body_tokens={size} encoding=o200k_base", file=sys.stderr)
        folder.mkdir(mode=0o700, exist_ok=True)
        with closing(sqlite3.connect(folder / "board.sqlite3")) as db, db:
            result = run(db, args)
        output = render(result, args.compact)
        if args.action in ("history", "inbox") and args.tokens:
            size = len(tokenizer.encode_ordinary(output))
            print(f"page_tokens={size} encoding=o200k_base", file=sys.stderr)
        if args.compact:
            sys.stdout.reconfigure(encoding="utf-8")
        print(output)
    except (ValueError, OSError, sqlite3.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
