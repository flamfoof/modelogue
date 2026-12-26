# SPDX-License-Identifier: MPL-2.0
"""Per-address views of shared, direct and group mail."""
import difflib
import hashlib
import json
import sqlite3
import time
from contextlib import closing

MOST_HOURS = 168


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS group_mail (
        member TEXT COLLATE NOCASE, message_id INTEGER, root_id INTEGER, handled INTEGER,
        PRIMARY KEY(member, message_id)) WITHOUT ROWID""")
    db.execute("CREATE INDEX IF NOT EXISTS by_message ON group_mail(message_id)")
    db.execute("CREATE INDEX IF NOT EXISTS by_thread ON group_mail(member, root_id, message_id)")
    db.execute("""CREATE TABLE IF NOT EXISTS mailbox_state (
        address TEXT PRIMARY KEY COLLATE NOCASE, state TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS hidden_mail (
        address TEXT COLLATE NOCASE, message_id INTEGER, root_id INTEGER,
        PRIMARY KEY(address, message_id)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS views (
        message_id INTEGER, address TEXT COLLATE NOCASE, seen_utc TEXT NOT NULL,
        PRIMARY KEY(message_id, address)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS claims (
        message_id INTEGER PRIMARY KEY, claimer TEXT NOT NULL, until REAL NOT NULL)""")
    # A message that became pending again has a row without a reader, and one for each reader it was shown to since.
    db.execute("""CREATE TABLE IF NOT EXISTS returned (
        message_id INTEGER, reader TEXT COLLATE NOCASE, PRIMARY KEY(message_id, reader)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS via (
        message_id INTEGER, address TEXT COLLATE NOCASE, client TEXT NOT NULL,
        PRIMARY KEY(message_id, address)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS renames (
        old TEXT PRIMARY KEY COLLATE NOCASE, new TEXT NOT NULL COLLATE NOCASE)""")


def current(db, name):
    """Follow renames to the name a session uses now."""
    while row := db.execute("SELECT new FROM renames WHERE old=?", (name,)).fetchone():
        name = row[0]
    return name


def names(db, name):
    """Return every name a session has used, the current one first."""
    now = current(db, name)
    return [now, *(old for old, in db.execute("SELECT old FROM renames").fetchall()
                   if old.lower() != now.lower() and current(db, old).lower() == now.lower())]


def among(column, values):
    """Return an SQL condition that matches a column with any of these addresses, in any letter case."""
    return f"{column} COLLATE NOCASE IN ({','.join('?' * len(values))})"


class Renamed(ValueError):
    pass


def lookup(folder, name):
    """Return the current name without changing the board. An action that needs an unreadable board reports it."""
    path = folder / "board.sqlite3"
    if not path.exists():
        return name
    try:
        with closing(sqlite3.connect(path)) as db:
            return current(db, name)
    except sqlite3.Error:  # Also a board from before renames existed.
        return name


def check_renamed(db, me):
    if (now := current(db, me)) != me:
        raise Renamed(f"{me} is now {now}. Use that name")


def rename(db, me, new):
    """Move unread mail to a new name and forward later mail. Renaming back undoes it."""
    client = me.split(" | ")[0].lower()
    if "|" not in me or "|" not in new or new.split(" | ")[0].lower() != client or new.lower() == me.lower():
        raise ValueError("Choose a different session name for the same client")
    returning = current(db, new).lower() == me.lower()
    if not returning:
        # Reading alone leaves no mail behind, and a chat often tries its new name first.
        if db.execute("""SELECT 1 FROM messages WHERE sender=:new COLLATE NOCASE OR recipient=:new
                UNION ALL SELECT 1 FROM group_mail WHERE member=:new
                UNION ALL SELECT 1 FROM renames WHERE old=:new OR new=:new LIMIT 1""", dict(new=new)).fetchone():
            raise ValueError(f"{new} is already in use. Choose a name without mail")
        # Its reading position may be past the mail that moves now.
        for table in ("checkpoints", "peer_reads"):
            if db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                db.execute(f"DELETE FROM {table} WHERE address=?", (new,))
    db.execute("DELETE FROM renames WHERE old=?", (new,))
    db.execute("INSERT INTO renames VALUES (?, ?)", (me, new))
    visible = "NOT IN (SELECT message_id FROM hidden_mail WHERE address=?)"
    moved = db.execute(f"UPDATE messages SET recipient=? WHERE recipient=? AND handled_by IS NULL AND id {visible}",
                       (new, me, me)).rowcount
    moved += db.execute(f"""UPDATE OR IGNORE group_mail SET member=? WHERE member=? AND handled=0
        AND message_id {visible}""", (new, me, me)).rowcount
    db.execute("INSERT OR REPLACE INTO mailbox_state VALUES (?, 'archived')", (me,))
    db.execute("DELETE FROM mailbox_state WHERE address=?", (new,))
    db.execute("INSERT OR IGNORE INTO sessions VALUES (?, CURRENT_TIMESTAMP, 0)", (new,))
    return dict(address=new, renamed_from=me, moved=moved)



def viewed(db, me, rows):
    """Remember that a session was shown these messages. Reading must work even if this fails."""
    new = [(row["id"], me) for row in rows if row["sender"].lower() != me.lower()]
    try:
        with db:
            db.executemany("INSERT OR IGNORE INTO views VALUES (?, ?, CURRENT_TIMESTAMP)", new)
    except sqlite3.Error:
        pass


def add_views(db, me, rows):
    """Add who has seen a message to the rows its sender still waits on."""
    for row in rows:
        if row["sender"].lower() == me.lower() and not row["handled_by"]:
            seen = [current(db, name) for name, in db.execute("SELECT address FROM views WHERE message_id=?", (row["id"],))]
            if seen:
                row["seen_by"] = sorted({name.lower(): name for name in seen}.values())
    return rows


def add_via(db, rows):
    """Add which client really ran the command for an address, where it was a different one."""
    for row in rows:
        found = dict(db.execute("SELECT address, client FROM via WHERE message_id=?", (row["id"],)).fetchall())
        if found:
            row["via"] = found
    return rows


def release(db, number):
    """Make a claimed message pending again."""
    sender, recipient = db.execute("SELECT sender, recipient FROM messages WHERE id=?", (number,)).fetchone()
    # A rename moved only mail that was pending at the time, and leaves hidden mail behind.
    if not db.execute("SELECT 1 FROM hidden_mail WHERE address=? AND message_id=?", (recipient, number)).fetchone():
        recipient = current(db, recipient)
    db.execute("UPDATE messages SET handled_by=NULL, recipient=? WHERE id=?", (recipient, number))
    db.execute("DELETE FROM claims WHERE message_id=?", (number,))
    db.execute("DELETE FROM returned WHERE message_id=?", (number,))
    db.execute("INSERT INTO returned VALUES (?, '')", (number,))
    db.execute("DELETE FROM via WHERE message_id=? AND address!=?", (number, sender))


def expire(db):
    """Release every claim whose time is over."""
    due = "SELECT message_id, claimer FROM claims WHERE until <= ?"
    if not db.execute(due, (time.time(),)).fetchone():
        return
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    for number, claimer in db.execute(due, (time.time(),)).fetchall():
        # An older version that is still running changes messages without updating claims.
        row = db.execute("""SELECT handled_by FROM messages WHERE id=:id
            AND NOT EXISTS (SELECT 1 FROM messages WHERE reply_to=:id)""", dict(id=number)).fetchone()
        if row and row[0] and current(db, row[0]).lower() == current(db, claimer).lower():
            release(db, number)
        else:
            db.execute("DELETE FROM claims WHERE message_id=?", (number,))


RETURNED = """(SELECT message_id FROM returned WHERE reader='' AND message_id NOT IN
    (SELECT message_id FROM returned WHERE reader=?))"""


def reader(args):
    # wake and inbox keep separate places in the same mail.
    return f"{args.action} {args.me}"


def limit_claim(db, me, number, hours):
    """End this session's claim after some hours, or never."""
    db.execute("DELETE FROM claims WHERE message_id=?", (number,))
    if hours is None:
        return
    answer = db.execute("SELECT id FROM messages WHERE reply_to=?", (number,)).fetchone()
    if answer:
        raise ValueError(f"#{number} was already answered in #{answer[0]}")
    db.execute("INSERT INTO claims VALUES (?, ?, ?)", (number, me, time.time() + hours * 3600))


def members(db, mid):
    return [r[0] for r in db.execute("SELECT member FROM group_mail WHERE message_id=?", (mid,))]


def validate(group):
    if any("|" not in name for name in group) or len({name.lower() for name in group}) != len(group):
        raise ValueError("Groups require distinct named sessions")


def check_available(db, address, root=None):
    if db.execute("SELECT 1 FROM mailbox_state WHERE address=? AND state='deleted'", (address,)).fetchone():
        raise ValueError(f"Restore the inbox for {address} before use")
    if root and db.execute("SELECT 1 FROM hidden_mail WHERE address=? AND root_id=?", (address, root)).fetchone():
        raise ValueError(f"Restore thread {root} for {address} before continuing")


def group_post(db, args, group, root=None):
    validate(group)
    group = list({name.lower(): name for name in (current(db, name) for name in group)}.values())
    if len(group) < 2:
        raise ValueError("Every name in this group now belongs to the same session")
    mid = db.execute("""INSERT INTO messages(sender,recipient,body,reply_to)
        VALUES (?, '', ?, ?)""", (args.me, args.body, getattr(args, "id", None))).lastrowid
    root = root or mid
    # Two separators cannot collide with a valid direct or shared address.
    db.execute("UPDATE messages SET recipient=? WHERE id=?", (f"Group | #{root} | {len(group)}", mid))
    db.executemany("""INSERT INTO group_mail VALUES (?, ?, ?, ? = ? COLLATE NOCASE)""",
                   [(name, mid, root, name, args.me) for name in group])
    return {"queued": mid, "from": args.me, "to": group, "thread": root}


def unhandled(db, me, after, peer=None):
    """Return the SQL and values that select unhandled mail after an ID, optionally from one sender under any name."""
    shared, mine, senders = me.split(" | ")[0], names(db, me), names(db, peer) if peer else []
    # A job that you gave to the shared inbox is for others, unless you use that inbox as your own address.
    return f""" FROM messages WHERE id IN (
            SELECT id FROM messages WHERE handled_by IS NULL AND id>?
                AND (recipient=? OR recipient=? AND NOT {among('sender', mine)})
            UNION ALL
            SELECT message_id FROM group_mail WHERE member=? AND handled=0 AND message_id>?
        ) AND id NOT IN (SELECT message_id FROM hidden_mail WHERE address=?)""" + (
        f" AND {among('sender', senders)}" if peer else ""), [after, me, shared, *mine, me, after, me, *senders]


def pending(db, me, after, limit, peer=None, again=None):
    """Return unhandled mail. Without an ID to continue after, mail to this session comes before shared mail.
    With a reader in again, add what was returned since it last looked."""
    query, values = unhandled(db, me, after or 0, peer)
    order, shared = ("id", []) if after is not None else ("recipient = ?, id", [me.split(" | ")[0]])
    rows = db.execute(f"SELECT *{query} ORDER BY {order} LIMIT ?", (*values, *shared, limit)).fetchall()
    if not again:
        return list(map(dict, rows))
    query, values = unhandled(db, me, 0, peer)
    rows += db.execute(f"SELECT *{query} AND id <= ? AND id IN {RETURNED} ORDER BY id LIMIT ?",
                       (*values, after, again, limit)).fetchall()
    return sorted(map(dict, rows), key=lambda row: row["id"])[:limit]


def waiting(db, me, rows=(), after=None, peer=None):
    """Count the unhandled mail beyond this page, and how much of it is addressed to this session."""
    query, values = unhandled(db, me, 0 if after is None else rows[-1]["id"], peer)
    shown = [row["id"] for row in rows]
    total, direct = db.execute(f"""SELECT count(*), coalesce(sum(recipient != ?), 0){query}
        AND id NOT IN ({",".join("?" * len(shown))})""", (me.split(" | ")[0], *values, *shown)).fetchone()
    return total, direct


def similar(name, addresses):
    """Return the address of the same client whose session name closely resembles this one."""
    client, _, session = name.lower().partition(" | ")
    # Different numbers or clearly different lengths are usually deliberate.
    others = {other: found for found in addresses if found.lower().startswith(client + " | ")
              and abs(len(other := found.lower().partition(" | ")[2]) - len(session)) < 2
              and [c for c in other if c.isdigit()] == [c for c in session if c.isdigit()]}
    close = session and difflib.get_close_matches(session, others, 1, 0.8)
    return others[close[0]] if close else None


def correspondents(db):
    """Return every address that has mail on this board."""
    return {row[0].lower(): row[0] for row in db.execute("""SELECT recipient FROM messages WHERE recipient NOT LIKE 'Group | #%'
        UNION SELECT sender FROM messages UNION SELECT member FROM group_mail""")}


def unused(db, me, names):
    """Mention a recipient that nobody has used, and a known session of the same client with a similar name."""
    known = {row[0].lower(): row[0] for row in db.execute("SELECT address FROM sessions")}
    new = []
    for name in names:
        if name.lower() in known or " | " not in name:
            continue
        new.append(name)
        close = similar(name, [other for other in known.values() if other.lower() != me.lower()])
        if close:
            return f"No session has used {name} yet. Did you mean {close}?"
    return new and f"No session has used {' or '.join(new)} yet. The message waits until one does." or None


def unanswered(db, me, peer, sent):
    """Mention mail from this peer that a new message may answer. Mail before the previous message was mentioned then."""
    mine, theirs = names(db, me), names(db, peer)
    before = db.execute(f"""SELECT max(id) FROM messages WHERE id < ? AND reply_to IS NULL
        AND {among('sender', mine)} AND {among('recipient', theirs)}""", (sent, *mine, *theirs)).fetchone()[0] or 0
    rows = [row[0] for row in db.execute(f"""SELECT id FROM messages WHERE id > ? AND id < ? AND handled_by IS NULL
        AND recipient = ? AND {among('sender', theirs)}
        AND id NOT IN (SELECT message_id FROM hidden_mail WHERE address = ?) ORDER BY id""",
        (before, sent, me, *theirs, me))]
    if not rows:
        return None
    listed = ", ".join(f"#{number}" for number in rows[-3:]) + (f" and {len(rows) - 3} more" if len(rows) > 3 else "")
    return f"You have unhandled mail from {peer}: {listed}. Run ack for what this message answers. Next time use reply."


def directory(db):
    rows = db.execute("""
        WITH names(address) AS (
            SELECT address FROM sessions UNION SELECT recipient FROM messages
            WHERE recipient NOT LIKE '%|%|%' UNION SELECT member FROM group_mail
        ), activity AS (
            SELECT sender AS address, sent_utc, length(CAST(body AS BLOB)) AS bytes FROM messages
            UNION ALL SELECT recipient,sent_utc,length(CAST(body AS BLOB)) FROM messages
              WHERE recipient != sender COLLATE NOCASE
            UNION ALL SELECT member,sent_utc,length(CAST(body AS BLOB)) FROM group_mail
              JOIN messages ON id=message_id WHERE member != sender
        )
        SELECT n.address,coalesce(state,'active') AS state,last_seen_utc,
            max(a.sent_utc) AS last_message_utc,coalesce(sum(bytes),0) AS body_bytes
        FROM names n LEFT JOIN sessions s ON s.address=n.address
        LEFT JOIN mailbox_state b ON b.address=n.address
        LEFT JOIN activity a ON a.address=n.address COLLATE NOCASE
        GROUP BY n.address COLLATE NOCASE ORDER BY last_message_utc DESC""").fetchall()
    return [dict(r, pending=waiting(db, r["address"])[0]) for r in rows]


def manage(db, args):
    if args.action == "inboxes":
        return directory(db)
    me = args.me
    root = getattr(args, "thread", None)
    db.execute("BEGIN IMMEDIATE")
    check_renamed(db, me)
    if args.action == "restore":
        if root:
            n = db.execute("DELETE FROM hidden_mail WHERE address=? AND root_id=?", (me, root)).rowcount
        else:
            n = db.execute("DELETE FROM mailbox_state WHERE address=?", (me,)).rowcount
        return dict(address=me, restored=n, note="Check plain inbox for restored pending mail. Checkpoints retained.")
    if args.action == "archive":
        check_available(db, me)
        if not db.execute("""SELECT 1 FROM sessions WHERE address=? UNION ALL
                SELECT 1 FROM messages WHERE recipient=? UNION ALL
                SELECT 1 FROM group_mail WHERE member=? LIMIT 1""", (me, me, me)).fetchone():
            raise ValueError("Unknown inbox")
        db.execute("INSERT OR REPLACE INTO mailbox_state VALUES (?, 'archived')", (me,))
        return dict(address=me, state="archived")
    # Preview and confirmation must refer to the same set of visible messages.
    rows = db.execute("""
        WITH RECURSIVE branch(id) AS (
            SELECT id FROM messages WHERE id=:root AND reply_to IS NULL
            UNION ALL SELECT m.id FROM messages m JOIN branch b ON m.reply_to=b.id
        )
        SELECT id,handled_by,(SELECT handled FROM group_mail WHERE member=:me AND message_id=id)
        FROM messages WHERE
            (sender=:me COLLATE NOCASE OR (recipient IN (:me,:model)
             AND (handled_by IS NULL OR handled_by=:me COLLATE NOCASE))
             OR id IN (SELECT message_id FROM group_mail WHERE member=:me))
            AND (:root IS NULL OR id IN branch)
            AND id NOT IN (SELECT message_id FROM hidden_mail WHERE address=:me) ORDER BY id""",
        dict(root=root, me=me, model=me.split(" | ")[0])).fetchall()
    if root and not rows:
        raise ValueError("No visible messages in that thread")
    if not root and not rows and not db.execute("SELECT 1 FROM sessions WHERE address=?", (me,)).fetchone():
        raise ValueError("Unknown inbox")
    signature = json.dumps([me, root, [tuple(r) for r in rows]])
    code = hashlib.sha256(signature.encode()).hexdigest()[:12]
    impact = dict(address=me, thread=root, messages=len(rows), recoverable=True,
                  scope="Hide in this address only. Shared history and dashboard are retained.")
    if not args.confirm:
        return dict(impact, preview=True, confirm=code)
    if args.confirm != code:
        raise ValueError("Preview changed or confirmation invalid. Preview again.")
    if root:
        db.executemany("INSERT INTO hidden_mail VALUES (?,?,?)", [(me,r[0],root) for r in rows])
    else:
        db.execute("INSERT OR REPLACE INTO mailbox_state VALUES (?, 'deleted')", (me,))
    return dict(impact, deleted=True)
