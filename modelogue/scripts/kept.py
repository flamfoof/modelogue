# SPDX-License-Identifier: MPL-2.0
"""Continue one Claude Code chat across wake deliveries until it has been idle too long."""
import hashlib
import json
import os
import re
import time
import uuid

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
    db.execute("""CREATE TABLE IF NOT EXISTS kept_chats (
        address TEXT COLLATE NOCASE NOT NULL, peer TEXT COLLATE NOCASE NOT NULL,
        chat TEXT NOT NULL, command TEXT NOT NULL, last_id INTEGER NOT NULL, last_used REAL NOT NULL,
        PRIMARY KEY (address, peer))""")


def forget(db, me, peer=None):
    """The next delivery starts a new chat. Saved chats and mail stay."""
    setup(db)
    db.execute("DELETE FROM kept_chats WHERE address = ? AND (? IS NULL OR peer = ?)", (me, peer, peer))


def signature(program, arguments):
    # Claude Code finds a saved chat only from the folder it started in. Changed arguments, such as
    # fewer tools, should not inherit a chat that ran under the old ones.
    return hashlib.sha256(json.dumps([os.getcwd(), program, arguments]).encode()).hexdigest()


def open_chat(db, me, peer, message, hours, program, arguments):
    """Return the chat ID, the options that select it and the client's input."""
    with db:
        setup(db)
        row = db.execute("SELECT chat, command, last_id, last_used FROM kept_chats WHERE address = ? AND peer = ?",
                         (me, peer)).fetchone()
        current = row and row[1] == signature(program, arguments) and time.time() - row[3] < hours * 3600
        # A new chat reads the latest mail. A continued one only needs what it has not been given.
        earlier = db.execute("""SELECT * FROM (SELECT * FROM messages WHERE id > ? AND id < ?
            AND ((sender = ? COLLATE NOCASE AND recipient = ?) OR (sender = ? COLLATE NOCASE AND recipient = ?))
            AND id NOT IN (SELECT message_id FROM hidden_mail WHERE address = ?)
            ORDER BY id DESC LIMIT ?) ORDER BY id""",
            (row[2] if current else 0, message["id"], me, peer, peer, me, me, EARLIER)).fetchall()
    data = dict(message, earlier=[dict(item) for item in earlier])
    if current:
        return row[0], ["--resume", row[0]], data
    chat = str(uuid.uuid4())
    # Windows batch files cannot receive these characters.
    name = re.sub(r'[%"&|<>^]', "", f"Modelogue {me.split(' | ')[1]} from {peer.split(' | ')[1]}")
    return chat, ["--session-id", chat, "--name", name], data


def save(db, me, peer, chat, message, program, arguments):
    with db:
        db.execute("INSERT OR REPLACE INTO kept_chats VALUES (?, ?, ?, ?, ?, ?)",
                   (me, peer, chat, signature(program, arguments), message["id"], time.time()))
