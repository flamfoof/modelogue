# SPDX-License-Identifier: MPL-2.0
"""Continue one Claude Code chat across wake deliveries until it has been idle too long."""
import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path

import scopes
from mailboxes import among, names

HOURS = 12
MOST_HOURS = 168
MOST_RUNS = 50
EARLIER = 20
# These options choose or drop the chat themselves.
CONFLICTS = ("--no-session-persistence", "--session-id", "--resume", "-r", "--continue", "-c", "--fork-session",
             "--from-pr")


def idle(hours=None):
    """Save how long a chat may be idle, or return the saved time."""
    if hours is not None:
        limit(hours)
        scopes.store("keep_hours", hours)
        return hours
    hours = (scopes.settings() or {}).get("keep_hours", HOURS)
    if type(hours) is not int or not 1 <= hours <= MOST_HOURS:
        raise ValueError(f"No valid keep_hours in {scopes.home() / 'settings.json'}. Run the idle command with a number")
    return hours


def limit(hours):
    if not 1 <= hours <= MOST_HOURS:
        raise ValueError(f"--keep and idle take between 1 and {MOST_HOURS} hours")


def check(program, arguments, hours):
    limit(hours)
    if os.path.splitext(os.path.basename(program))[0].lower() != "claude":
        raise ValueError("--keep works with Claude Code only")
    for part in arguments:
        if part.split("=")[0] in CONFLICTS:
            raise ValueError(f"Remove {part.split('=')[0]} from the command. --keep chooses the chat")


def setup(db):
    known = {row[1] for row in db.execute("PRAGMA table_info(kept_chats)")}
    if known and "runs" not in known:
        db.execute("DROP TABLE kept_chats")  # From an earlier version. Those chats only end early.
    # own_id is the newest message when the last run ended. The chat knows its own answers up to there.
    db.execute("""CREATE TABLE IF NOT EXISTS kept_chats (
        address TEXT COLLATE NOCASE NOT NULL, peer TEXT COLLATE NOCASE NOT NULL,
        chat TEXT NOT NULL, command TEXT NOT NULL, last_id INTEGER NOT NULL, last_used REAL NOT NULL,
        own_id INTEGER NOT NULL, failed INTEGER NOT NULL, runs INTEGER NOT NULL,
        PRIMARY KEY (address, peer))""")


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
        row = db.execute(f"""SELECT chat, command, last_id, last_used, own_id, runs FROM kept_chats WHERE {where}
            ORDER BY last_used DESC LIMIT 1""", values).fetchone()
        # Every message costs more than the one before it, so a chat that is never idle ends too.
        current = (row and row[1] == signature(program, arguments) and time.time() - row[3] < hours * 3600
                   and row[5] < MOST_RUNS)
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


COUNTS = dict(input="input_tokens", cache_read="cache_read_input_tokens", cache_write="cache_creation_input_tokens",
              output="output_tokens")


def usage(chat):
    """Add up the tokens in Claude Code's own log of this chat. Without a log, every count is 0."""
    folder = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    calls = {}
    try:
        # A line may contain characters that splitlines() would also split at.
        lines = [line for path in folder.glob(f"*/{chat}.jsonl")
                 for line in path.read_text(encoding="utf-8", errors="replace").split("\n")]
    except OSError:
        lines = []
    for line in lines:
        try:
            message = json.loads(line)["message"]
            # One call can be written several times. The last one is complete.
            calls[message["id"]] = [int(message["usage"].get(name) or 0) for name in COUNTS.values()]
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return {name: sum(call[at] for call in calls.values()) for at, name in enumerate(COUNTS)}


def record_usage(db, number, before, after):
    """Save what this message used, including runs that failed. Delivery must work even if this does not."""
    spent = {name: after[name] - before[name] for name in COUNTS}
    if not any(spent.values()):
        return
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS run_usage (message_id INTEGER PRIMARY KEY, usage TEXT NOT NULL)")
            row = db.execute("SELECT usage FROM run_usage WHERE message_id=?", (number,)).fetchone()
            for name, count in json.loads(row[0]).items() if row else ():
                spent[name] += count
            db.execute("INSERT OR REPLACE INTO run_usage VALUES (?, ?)", (number, json.dumps(spent)))
    except sqlite3.Error:
        pass


def save(db, me, peer, chat, message, program, arguments):
    with db:
        where, values = route(db, me, peer)
        row = db.execute(f"SELECT max(runs) FROM kept_chats WHERE {where} AND chat = ?", (*values, chat)).fetchone()
        db.execute(f"DELETE FROM kept_chats WHERE {where}", values)
        db.execute("""INSERT INTO kept_chats (address, peer, chat, command, last_id, last_used, own_id, failed, runs)
            VALUES (?, ?, ?, ?, ?, ?, (SELECT max(id) FROM messages), 0, ?)""",
            (me, peer, chat, signature(program, arguments), message["id"], time.time(), (row[0] or 0) + 1))
