# SPDX-License-Identifier: MPL-2.0
"""Per-address views of shared, direct and group mail."""
import difflib
import hashlib
import json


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
    mid = db.execute("""INSERT INTO messages(sender,recipient,body,reply_to)
        VALUES (?, '', ?, ?)""", (args.me, args.body, getattr(args, "id", None))).lastrowid
    root = root or mid
    # Two separators cannot collide with a valid direct or shared address.
    db.execute("UPDATE messages SET recipient=? WHERE id=?", (f"Group | #{root} | {len(group)}", mid))
    db.executemany("""INSERT INTO group_mail VALUES (?, ?, ?, ? = ? COLLATE NOCASE)""",
                   [(name, mid, root, name, args.me) for name in group])
    return {"queued": mid, "from": args.me, "to": group, "thread": root}


def pending_ids(me, after):
    return (me, me.split(" | ")[0], after, me, after, me)


PENDING = """ FROM messages WHERE id IN (
            SELECT id FROM messages WHERE recipient IN (?,?) AND handled_by IS NULL AND id>?
            UNION ALL
            SELECT message_id FROM group_mail WHERE member=? AND handled=0 AND message_id>?
        ) AND id NOT IN (SELECT message_id FROM hidden_mail WHERE address=?)"""


def pending(db, me, after, limit):
    return [dict(row) for row in db.execute("SELECT *" + PENDING + " ORDER BY id LIMIT ?",
                                          (*pending_ids(me, after), limit))]


def waiting(db, me, after):
    return db.execute("SELECT count(*)" + PENDING, pending_ids(me, after)).fetchone()[0]


def likely_typo(db, me, names):
    """Mention a recipient nobody has used when it closely resembles the same client's known session."""
    known = {row[0].lower(): row[0] for row in db.execute("SELECT address FROM sessions")}
    for name in names:
        client, _, session = name.lower().partition(" | ")
        if name.lower() in known or not session:
            continue
        # Different numbers or clearly different lengths are usually deliberate.
        others = [other for key in known if key != me.lower() and key.startswith(client + " | ")
                  and abs(len(other := key.partition(" | ")[2]) - len(session)) < 2
                  and [c for c in other if c.isdigit()] == [c for c in session if c.isdigit()]]
        close = difflib.get_close_matches(session, others, 1, 0.8)
        if close:
            return f"No session has used {name} yet. Did you mean {known[f'{client} | {close[0]}']}?"
    return None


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
    return [dict(r, pending=waiting(db, r["address"], 0)) for r in rows]


def manage(db, args):
    if args.action == "inboxes":
        return directory(db)
    me = args.me
    root = getattr(args, "thread", None)
    db.execute("BEGIN IMMEDIATE")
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
