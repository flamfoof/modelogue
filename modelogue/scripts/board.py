"""On-demand local inboxes for named agent sessions."""
import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path


def address(value):
    parts = [part.strip() for part in value.split("|")]
    if len(parts) > 2 or not value.isprintable() or not all(parts):
        raise argparse.ArgumentTypeError("Expected Model or Model | Session")
    return " | ".join(parts)


def run(db, args):
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY, sent_utc TEXT DEFAULT CURRENT_TIMESTAMP,
        sender TEXT NOT NULL, recipient TEXT NOT NULL COLLATE NOCASE,
        body TEXT NOT NULL, reply_to INTEGER REFERENCES messages(id), handled_by TEXT
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS inbox ON messages(recipient, handled_by, id)")
    inboxes = (args.me, args.me.split(" | ")[0])
    if args.action == "inbox":
        return [dict(row) for row in db.execute("""
            SELECT * FROM messages WHERE recipient IN (?, ?) AND handled_by IS NULL
            ORDER BY id LIMIT 20""", inboxes)]

    if args.action != "ack" and not args.body.strip():
        raise ValueError("Empty message")
    with db:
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
    parser.add_argument("--me", required=True, type=address)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("inbox")
    send = actions.add_parser("send")
    send.add_argument("to", type=address)
    send.add_argument("body")
    actions.add_parser("ack").add_argument("id", type=int)
    reply = actions.add_parser("reply")
    reply.add_argument("id", type=int)
    reply.add_argument("body")
    args = parser.parse_args()
    folder = Path.home() / ".modelogue"
    try:
        folder.mkdir(mode=0o700, exist_ok=True)
        with closing(sqlite3.connect(folder / "board.sqlite3")) as db:
            print(json.dumps(run(db, args)))
    except (ValueError, OSError, sqlite3.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
