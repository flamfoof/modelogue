# SPDX-License-Identifier: MPL-2.0
"""Continue one Claude Code chat across wake deliveries until it has been idle too long."""
import hashlib
import json
import os
import re
import time
import uuid

from mailboxes import among, names

HOURS = 24
MOST_HOURS = 168
EARLIER = 20
# These options choose or drop the chat themselves.
CONFLICTS = ("--no-session-persistence", "--session-id", "--resume", "-r", "--continue", "-c", "--fork-session",
             "--from-pr")


def check(program, arguments, hours):
    if not 1 <= hours <= MOST_HOURS:
        raise ValueError(f"--keep must be between 1 and {MOST_HOURS} hours")
    if os.path.splitext(os.path.basename(program))[0].lower() != "claude":
        raise ValueError("--keep works with Claude Code only")
    for part in arguments:
        if part.split("=")[0] in CONFLICTS:
            raise ValueError(f"Remove {part.split('=')[0]} from the command. --keep chooses the chat")


def setup(db):
    known = {row[1] for row in db.execute("PRAGMA table_info(kept_chats)")}
    if known and "failed" not in known:
        db.execute("DROP TABLE kept_chats")  # From v0.14.17. Those chats only end early.
    # own_id is the newest message when the last run ended. The chat knows its own answers up to there.
    db.execute("""CREATE TABLE IF NOT EXISTS kept_chats (
        address TEXT COLLATE NOCASE NOT NULL, peer TEXT COLLATE NOCASE NOT NULL,
        chat TEXT NOT NULL, command TEXT NOT NULL, last_id INTEGER NOT NULL, last_used REAL NOT NULL,
        own_id INTEGER NOT NULL, failed INTEGER NOT NULL, PRIMARY KEY (address, peer))""")


def route(db, me, peer):
    """Return the condition for this pair's chats and its values. Chats stay when either side is renamed."""
    mine, theirs = names(db, me), names(db, peer)
    return f"{among('address', mine)} AND {among('peer', theirs)}", [*mine, *theirs]


def forget(db, me):
    """The next delivery from anyone starts a new chat. Saved chats and mail stay."""
    setup(db)
    mine = names(db, me)
    db.execute(f"DELETE FROM kept_chats WHERE {among('address', mine)}", mine)


def failed(db, me, peer, chat):
    """Let a chat fail once, because a usage limit passes. A second failure can mean that the saved chat is gone."""
    with db:
        where, values = route(db, me, peer)
        db.execute(f"DELETE FROM kept_chats WHERE {where} AND (chat != ? OR failed)", (*values, chat))
        db.execute(f"UPDATE kept_chats SET failed = 1 WHERE {where}", values)


def signature(program, arguments):
    # Claude Code finds a saved chat only from the folder it started in. Changed arguments, such as
    # fewer tools, should not inherit a chat that ran under the old ones.
    return hashlib.sha256(json.dumps([os.getcwd(), program, arguments]).encode()).hexdigest()


def open_chat(db, me, peer, message, hours, program, arguments):
    """Return the chat ID, the options that select it and the client's input."""
    with db:
        setup(db)
        where, values = route(db, me, peer)
        row = db.execute(f"""SELECT chat, command, last_id, last_used, own_id FROM kept_chats WHERE {where}
            ORDER BY last_used DESC LIMIT 1""", values).fetchone()
        current = row and row[1] == signature(program, arguments) and time.time() - row[3] < hours * 3600
        mine, theirs = names(db, me), names(db, peer)
        # A new chat reads the latest mail. A continued one only needs what it has not been given or written.
        earlier = db.execute(f"""SELECT * FROM (SELECT * FROM messages WHERE
            (id > ? AND {among('sender', mine)} AND {among('recipient', theirs)}
             OR id > ? AND id < ? AND {among('sender', theirs)} AND {among('recipient', mine)})
            AND id NOT IN (SELECT message_id FROM hidden_mail WHERE {among('address', mine)})
            ORDER BY id DESC LIMIT ?) ORDER BY id""",
            (row[4] if current else 0, *mine, *theirs, row[2] if current else 0, message["id"], *theirs, *mine,
             *mine, EARLIER)).fetchall()
    data = dict(message, earlier=[dict(item) for item in earlier])
    if current:
        return row[0], ["--resume", row[0]], data
    chat = str(uuid.uuid4())
    # Windows batch files cannot receive these characters.
    name = re.sub(r'[%"&|<>^]', "", f"Modelogue {me.split(' | ')[1]} from {peer.split(' | ')[1]}")
    return chat, ["--session-id", chat, "--name", name], data


def save(db, me, peer, chat, message, program, arguments):
    with db:
        where, values = route(db, me, peer)
        db.execute(f"DELETE FROM kept_chats WHERE {where}", values)
        db.execute("""INSERT INTO kept_chats (address, peer, chat, command, last_id, last_used, own_id, failed)
            VALUES (?, ?, ?, ?, ?, ?, (SELECT max(id) FROM messages), 0)""",
            (me, peer, chat, signature(program, arguments), message["id"], time.time()))
