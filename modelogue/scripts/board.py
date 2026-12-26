# SPDX-License-Identifier: MPL-2.0
"""On-demand local inboxes for named agent sessions."""
import argparse
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path
from urllib.parse import quote

import alerts
from delivery import notify, wait_for_mail, wake_lock
import kept
import mailboxes
import scopes
from programs import check_arguments, command_line, find, protected

# Longest answer wake --reply sends, and the longest conversation it still answers in.
REPLY_LIMIT = 20_000
REPLY_THREAD = 20
CLIENTS = ("claude", "codex", "antigravity", "gemini", "opencode")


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


def compact_rows(messages):
    fields = ["id", "sender", "recipient", "reply_to", "handled_by", "body"]
    for extra in ("seen_by", "via"):
        if any(extra in message for message in messages):
            fields.insert(-1, extra)
    return [fields, *([message.get(key) for key in fields] for message in messages)] if messages else []


def render(result, compact):
    if not compact or not result:
        return json.dumps(result)
    return json.dumps(compact_rows(result), ensure_ascii=False, separators=(",", ":"))


def other_client(me):
    """Return the client whose shell runs this command, if the address names a different one.

    This is a hint, not proof. An assistant that was started from another one's shell looks the same."""
    found = [name for name, mark in (("Claude", "CLAUDECODE"), ("Codex", "CODEX_THREAD_ID")) if os.environ.get(mark)]
    claimed = me.split(" | ")[0].lower()
    return found[0] if len(found) == 1 and claimed in CLIENTS and claimed != found[0].lower() else None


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
        id NOT IN (SELECT message_id FROM hidden_mail WHERE address=:me) AND
        (sender = :me COLLATE NOCASE OR id IN (SELECT message_id FROM group_mail WHERE member=:me) OR
         (recipient IN (:me, :model) AND
          (handled_by IS NULL OR handled_by = :me COLLATE NOCASE)))"""
    group = args.thread and db.execute(
        "SELECT 1 FROM group_mail WHERE message_id=? AND root_id=message_id", (args.thread,)).fetchone()
    if group:
        query = """SELECT m.* FROM group_mail g JOIN messages m ON m.id=g.message_id
            WHERE g.member=:me AND g.root_id=:thread
            AND m.id NOT IN (SELECT message_id FROM hidden_mail WHERE address=:me)"""
    elif args.thread:
        query += """ AND id IN (WITH RECURSIVE chain(mid) AS (
            SELECT id FROM messages WHERE id=:thread AND reply_to IS NULL
            UNION ALL SELECT m.id FROM messages m JOIN chain ON m.reply_to=chain.mid)
            SELECT mid FROM chain)"""
    if args.peer:
        query += """ AND (
            (sender = :me COLLATE NOCASE AND
             (recipient = :peer OR handled_by = :peer COLLATE NOCASE)) OR
            (sender = :peer COLLATE NOCASE AND recipient IN (:me, :model)))"""
    if args.before is not None:
        query += " AND id < :before"
    if group and args.catch_up:
        params = dict(vars(args), model=inboxes[1])
        unread = db.execute(query + " AND id > :after ORDER BY id LIMIT 100", params).fetchall()
        if 0 < len(unread) < 3:
            unread = db.execute(query + " ORDER BY id DESC LIMIT 3", params).fetchall()[::-1]
        return [dict(row) for row in unread]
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


def look(folder):
    """Open a board read-only, or return None if there is none."""
    path = Path(folder).absolute() / "board.sqlite3"
    try:
        path.stat()  # Unlike exists(), this reports a board that cannot be read.
    except FileNotFoundError:
        return None
    # Read-only, so a board that moves away now is not replaced by an empty one.
    # as_uri() would turn a network share into a host name, which SQLite refuses.
    location = path.as_posix()
    uri = "file://" + ("" if location.startswith("/") else "/") + quote(location) + "?mode=ro"
    try:
        return sqlite3.connect(uri, uri=True)
    except sqlite3.OperationalError:
        if path.exists():
            raise
        return None


def missing(db, me, place):
    """Explain an empty inbox: the name is misspelled, or its mail is in another inbox."""
    known = mailboxes.correspondents(db)
    if me.lower() in known:
        return None
    close = mailboxes.similar(me, known.values())
    if close:
        return f"{me} has no mail here. Did you mean {close}?"
    found = []
    for other in scopes.everywhere():
        if other.folder != place.folder:
            try:
                with closing(look(other.folder)) as board:
                    found += [other.name] * (me.lower() in mailboxes.correspondents(board))
            except (sqlite3.Error, OSError, AttributeError):  # An old or damaged board, or one that just moved.
                continue
    if found:
        return (f"This is the inbox for {place.name}. {me} has mail in the inbox for {', '.join(found[:3])}"
                f"{' and others' if len(found) > 3 else ''}. To read it, run this from that folder or add --folder "
                "with its path before the command.")
    return None


def sessions(folder):
    """List known sessions without creating an inbox or registering the caller."""
    db = look(folder)
    if not db:
        return []
    with closing(db):
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")  # Both reads below must see the same state.
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "sessions" not in tables:
            return []
        hidden = "WHERE address NOT IN (SELECT address FROM mailbox_state)" if "mailbox_state" in tables else ""
        return [dict(row) for row in db.execute(f"""
            SELECT address, last_seen_utc, CASE
                WHEN offline THEN 'offline'
                WHEN last_seen_utc >= datetime('now', '-5 minutes') THEN 'recent'
                ELSE 'idle' END AS status
            FROM sessions {hidden} ORDER BY last_seen_utc DESC, address""")]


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
    mailboxes.setup(db)
    mailboxes.expire(db)
    if args.action in ("inboxes", "archive", "restore", "delete"):
        db.commit()  # It starts its own transaction.
        if args.action == "delete" and args.confirm:
            result = mailboxes.manage(db, args)
            kept.forget(db, args.me)  # A chat that remembers the deleted mail must not continue.
            return result
        return mailboxes.manage(db, args)
    mailboxes.check_available(db, args.me)
    if args.action == "rename" and not db.execute("""SELECT 1 FROM sessions WHERE address=:me
            UNION ALL SELECT 1 FROM messages WHERE recipient=:me
            UNION ALL SELECT 1 FROM group_mail WHERE member=:me LIMIT 1""", dict(me=args.me)).fetchone():
        raise ValueError(f"Unknown session {args.me}. Give the old name with --me")
    db.execute("""INSERT INTO sessions VALUES (?, CURRENT_TIMESTAMP, ?)
        ON CONFLICT(address) DO UPDATE SET
        last_seen_utc = excluded.last_seen_utc, offline = excluded.offline""",
        (args.me, args.action == "leave"))
    if args.action != "history":
        # That write locked the board, so no rename can happen between this check and the rest.
        mailboxes.check_renamed(db, args.me)
    if args.action == "rename":
        return mailboxes.rename(db, args.me, args.new_name)
    if args.action == "leave":
        return {"address": args.me, "status": "offline"}
    inboxes = (args.me, args.me.split(" | ")[0])
    args.track_peer = args.new and args.action == "history" and "|" in (args.peer or "")
    if args.new and not args.track_peer:
        args.view = f"|thread|{args.thread}" if args.thread else args.peer or ""
        db.execute("""CREATE TABLE IF NOT EXISTS checkpoints (
            address TEXT COLLATE NOCASE NOT NULL, action TEXT NOT NULL,
            peer TEXT COLLATE NOCASE NOT NULL, last_id INTEGER NOT NULL,
            PRIMARY KEY (address, action, peer))""")
        # Mail that wake delivered stays unread, so a rename moves it. Without the old name's place, it would run again.
        mine, views = ([mailboxes.names(db, name) for name in (args.me, args.peer)] if args.action == "wake"
                       else ([args.me], [args.view]))
        if args.action == "inbox" and args.peer:
            views = ["", *mailboxes.names(db, args.peer)]  # What a full check already showed is not new.
        args.after = db.execute(f"""SELECT max(last_id) FROM checkpoints WHERE action = ?
            AND {mailboxes.among("address", mine)} AND {mailboxes.among("peer", views)}""",
            (args.action, *mine, *views)).fetchone()[0] or 0
    if args.action == "history":
        return mailboxes.add_via(db, mailboxes.add_views(db, args.me, history(db, args, inboxes)))
    if args.action == "wake":
        peers = mailboxes.names(db, args.peer)
        return [dict(row) for row in db.execute(f"""
            SELECT * FROM messages WHERE recipient = ? AND {mailboxes.among("sender", peers)}
            AND handled_by IS NULL AND (id > ? OR id IN {mailboxes.RETURNED})
            AND id NOT IN (SELECT message_id FROM hidden_mail WHERE address=?) ORDER BY id LIMIT 1""",
            (args.me, *peers, args.after, mailboxes.reader(args), args.me))]
    if args.action == "inbox":
        return mailboxes.add_via(db, mailboxes.pending(db, args.me, args.after, args.limit, args.peer,
                                                      mailboxes.reader(args) if args.new else None))

    if args.action != "ack" and not args.body.strip():
        raise ValueError("Empty message")
    if args.action == "send" and getattr(args, "cc", None):
        return mailboxes.group_post(db, args, [args.me, args.to, *args.cc])
    if args.action in ("reply", "ack"):
        if db.execute("SELECT 1 FROM hidden_mail WHERE address=? AND message_id=?", (args.me,args.id)).fetchone():
            raise ValueError("Restore this thread before handling it")
        group = db.execute("SELECT root_id FROM group_mail WHERE member=? AND message_id=?",
                           (args.me, args.id)).fetchone()
        if getattr(args, "undo", False):
            return unclaim(db, args, group)
        hours = getattr(args, "hours", None)
        if hours is not None and not 1 <= hours <= mailboxes.MOST_HOURS:
            raise ValueError(f"--for takes between 1 and {mailboxes.MOST_HOURS} hours")
        if group:
            if hours is not None:
                raise ValueError("--for does not work in a group, where each member handles their own copy")
            db.execute("UPDATE group_mail SET handled=1 WHERE member=? AND message_id=?", (args.me, args.id))
            if args.action == "ack":
                return {"id": args.id, "handled_by": args.me}
            return mailboxes.group_post(db, args, mailboxes.members(db, args.id), group[0])
        # Claim and reply in one transaction so two sessions cannot both win.
        mine = mailboxes.names(db, args.me)
        to_me = mailboxes.among("recipient", [*mine, inboxes[1]])
        earlier = db.execute(f"SELECT 1 FROM messages WHERE id = ? AND {mailboxes.among('handled_by', mine)}",
                             (args.id, *mine)).fetchone()
        answered = db.execute(f"SELECT max(id) FROM messages WHERE reply_to = ? AND {mailboxes.among('sender', mine)}",
                              (args.id, *mine)).fetchone()[0]
        changed = db.execute(f"""
            UPDATE messages SET handled_by = ?
            WHERE id = ? AND {to_me}
            AND (handled_by IS NULL OR {mailboxes.among("handled_by", mine)})
            """, (args.me, args.id, *mine, inboxes[1], *mine))
        if not changed.rowcount:
            row = db.execute(f"SELECT handled_by FROM messages WHERE id = ? AND {to_me}",
                             (args.id, *mine, inboxes[1])).fetchone()
            raise ValueError(f"#{args.id} is already claimed by {row[0]}" if row else
                             f"#{args.id} is missing or addressed elsewhere")
        mailboxes.limit_claim(db, args.me, args.id, hours)
        if args.action == "ack":
            return {"id": args.id, "handled_by": args.me} | (dict(already_yours=True, note=(
                "This address had already claimed it. If another chat uses the same name, that chat may be working on it."
                )) if earlier else {})
        args.to = db.execute("SELECT sender FROM messages WHERE id = ?", (args.id,)).fetchone()[0]
    args.to = mailboxes.current(db, args.to)
    sent = db.execute("""
        INSERT INTO messages(sender, recipient, body, reply_to) VALUES (?, ?, ?, ?)
        """, (args.me, args.to, args.body, getattr(args, "id", None)))
    result = {"queued": sent.lastrowid, "from": args.me, "to": args.to}
    if args.action == "reply" and answered:
        result["note"] = f"This address had already answered in #{answered}. Another chat may use the same name."
    return result


def unclaim(db, args, group):
    """Make a handled message pending again, for example when the session that claimed it has stopped."""
    mine = mailboxes.names(db, args.me)
    row = db.execute("SELECT sender, recipient, handled_by FROM messages WHERE id = ?", (args.id,)).fetchone()
    same = {name.lower() for name in mine}
    if not row or not group and not {row[0].lower(), row[1].lower()} & {*same, args.me.split(" | ")[0].lower()}:
        raise ValueError(f"#{args.id} is missing or addressed elsewhere")
    sender, recipient, claimer = row
    if group:
        if sender.lower() in same:
            raise ValueError(f"#{args.id} is your own message. In a group, each member undoes their own ack")
        claimer = db.execute("SELECT handled FROM group_mail WHERE member=? AND message_id=?", (args.me, args.id)).fetchone()[0]
    if not claimer:
        raise ValueError(f"#{args.id} is not claimed")
    if not group and not {claimer.lower(), sender.lower()} & same:
        raise ValueError(f"Only {claimer} or {sender} can undo this claim")
    # In a group, only this member's own answer counts.
    only = f" AND {mailboxes.among('sender', mine)}" if group else ""
    answer = db.execute("SELECT id FROM messages WHERE reply_to = ?" + only, (args.id, *(mine if group else ()))).fetchone()
    if answer:
        raise ValueError(f"#{args.id} was already answered in #{answer[0]}")
    if group:
        db.execute("UPDATE group_mail SET handled=0 WHERE member=? AND message_id=?", (args.me, args.id))
        db.execute("DELETE FROM via WHERE address=? AND message_id=?", (args.me, args.id))
    else:
        mailboxes.release(db, args.id)
    return {"id": args.id, "handled_by": None}


def check_page(args):
    args.catch_up = args.new and args.thread is not None and args.limit is None
    if args.limit is None:
        args.limit = 3
    if not 1 <= args.limit <= 100:
        raise ValueError("--limit must be between 1 and 100")


def check_discussion(args):
    group = [args.me, args.peer, *args.cc]
    mailboxes.validate(group)
    if not {name.split(" | ")[0].lower() for name in group} <= {"claude", "codex", "ollama"}:
        raise ValueError("converse works with named Claude, Codex or Ollama sessions only")
    if args.agent_budget is not None and args.agent_budget < 1:
        raise ValueError("--agent-budget must be positive")
    if not args.task.strip() or args.turns < 1 or args.budget < 1 or (
            args.usage_limit is not None and args.usage_limit < 1):
        raise ValueError("Provide a nonempty task and positive conversation limits")


@contextmanager
def open_board(folder):
    folder.mkdir(mode=0o700, exist_ok=True)
    with closing(sqlite3.connect(folder / "board.sqlite3")) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS listeners (
            port INTEGER PRIMARY KEY CHECK (port BETWEEN 1 AND 65535),
            address TEXT COLLATE NOCASE NOT NULL, model TEXT COLLATE NOCASE,
            expires REAL NOT NULL)""")
        yield db


def perform(db, args):
    """Run one board action, commit it, then signal any listeners."""
    if args.wait:
        return wait_for_mail(db, args, run)
    if getattr(args, "alert", False):
        alerts.check(args)
    wanted = getattr(args, "to", None)
    with db:
        result = run(db, args)
        if getattr(args, "via", None) and args.action in ("send", "reply", "ack") and not getattr(args, "undo", False):
            db.executemany("INSERT OR REPLACE INTO via VALUES (?, ?, ?)",
                           [(number, args.me, args.via) for number in (result.get("queued"), getattr(args, "id", None)) if number])
        if args.action == "send":
            note = mailboxes.unused(db, args.me, [args.to, *(getattr(args, "cc", None) or [])])
            if wanted != args.to:
                note = f"{wanted} is now {args.to}. Use the new name."
            if not getattr(args, "cc", None) and args.to != args.me:
                note = " ".join(filter(None, (note, mailboxes.unanswered(db, args.me, args.to, result["queued"]))))
            result.update(note and {"note": note} or {})
    if args.action in ("send", "reply"):
        for who in result["to"] if "thread" in result else [args.to]:
            if who != args.me or "thread" not in result:
                notify(db, who)
        alert = alerts.after_post(db, args, result)
        if alert:
            result["alert"] = alert
    if args.action in ("reply", "ack"):
        alerts.seen(db, args.me, [args.id])
    if args.action == "rename":
        # Permission to alert belongs to the chat the user chose, not to a name.
        if alerts.turn_off(alerts.folder_of(db), args.me, args.new_name):
            result["note"] = "Alerts are off now. Turn alerts on again under the new name."
    return result


def save_progress(db, args, result):
    """Record a delivered --new page. Call only once the reader has it."""
    if not args.new or not result:
        return
    with db:
        if args.action in ("inbox", "wake"):
            db.executemany("""INSERT OR IGNORE INTO returned
                SELECT message_id, ? FROM returned WHERE message_id=? AND reader=''""",
                [(mailboxes.reader(args), row["id"]) for row in result])
        if args.track_peer:
            db.executemany("INSERT OR IGNORE INTO peer_reads VALUES (?, ?, ?)",
                           [(args.me, args.peer, row["id"]) for row in result])
        else:
            # Failed output can be retried. An older concurrent reader cannot rewind progress.
            db.execute("""INSERT INTO checkpoints VALUES (?, ?, ?, ?)
                ON CONFLICT(address, action, peer) DO UPDATE SET
                last_id = max(last_id, excluded.last_id)""",
                (args.me, args.action, args.view, result[-1]["id"]))


def check_reply(arguments):
    """Refuse output formats meant for programs, because wake --reply sends the output as it is."""
    for part, after in zip(arguments, [*arguments[1:], ""]):
        name, _, value = part.partition("=")
        if name == "--json" or name == "--output-format" and (value or after) != "text":
            raise ValueError(f"--reply sends the output to the other session, so it must be plain text. Remove {name}")


def deliver(db, args, program, result):
    """Run the operator's command with one message on stdin. With --reply, send its output back as the answer."""
    message, options, arguments = result[0], [], args.command[2:]
    if args.reply:
        size = db.execute("""WITH RECURSIVE up(id) AS (SELECT ? UNION ALL
                SELECT reply_to FROM messages JOIN up USING(id) WHERE reply_to IS NOT NULL),
            thread(id) AS (SELECT min(id) FROM up UNION ALL
                SELECT m.id FROM messages m JOIN thread t ON m.reply_to = t.id)
            SELECT count(*) FROM thread""", (message["id"],)).fetchone()[0]
        if size > REPLY_THREAD:
            # Two sessions that answer each other automatically always stay in one conversation.
            save_progress(db, args, result)
            raise SystemExit(f"This conversation has more than {REPLY_THREAD} messages, so --reply did not start the "
                             f"command. Message #{message['id']} stays in the inbox.")
    if args.keep is not None:
        chat, options, message = kept.open_chat(db, args.me, args.peer, message, args.keep, program, arguments)
        before = kept.usage(chat)
    # The local operator chooses argv. Only stdin contains peer data. Claude Code attaches the file after an @ in its
    # input, even without tools, so a message could read local files. Escaped, the JSON still means the same.
    child = subprocess.run(command_line([program, *options, *arguments]), env=protected(),
                           input=json.dumps(message).replace("@", "\\u0040").encode(),
                           stdout=subprocess.PIPE if args.reply else None)
    if args.keep is not None:
        kept.record_usage(db, message["id"], before, kept.usage(chat))
    args.me = mailboxes.current(db, args.me)  # It may have been renamed while the command ran.
    if child.returncode:
        if args.keep is not None:
            kept.failed(db, args.me, args.peer, chat)
        show(child.stdout)
        raise SystemExit(child.returncode)
    # The command has run and may have cost something, so this message is not offered again whatever happens next.
    save_progress(db, args, result)
    mailboxes.viewed(db, args.me, result)
    try:
        if args.reply:
            answer(db, args, message["id"], child.stdout.decode("utf-8", "replace").strip())
    finally:
        if args.keep is not None:
            kept.save(db, args.me, args.peer, chat, message, program, arguments)
        show(child.stdout)


def show(output):
    """Copy the command's output to the terminal, if there still is one."""
    if not output or sys.stdout is None:
        return
    try:
        sys.stdout.buffer.write(output)
        sys.stdout.buffer.flush()
    except OSError:
        # Python flushes again when it exits, and would report a failure then.
        sys.stdout = None


def answer(db, args, number, body):
    if not 0 < len(body) <= REPLY_LIMIT:
        raise SystemExit(f"The output was {'too long' if body else 'empty'}, so it was not sent. Message #{number} "
                         "stays in the inbox.")
    try:
        # Claim it first. The command may have answered by itself, or another session may have. The claim is only
        # saved together with the answer, and it locks the board, so no rename can happen in between.
        claimed = db.execute("UPDATE messages SET handled_by = ? WHERE id = ? AND handled_by IS NULL",
                             (args.me, number)).rowcount
        if not claimed:
            db.rollback()
            raise SystemExit(f"Message #{number} was already handled, so the output was not sent.")
        args.me = mailboxes.current(db, args.me)
        sent = perform(db, argparse.Namespace(action="reply", me=args.me, id=number, body=body, new=False, wait=None,
                                              via=getattr(args, "via", None)))
    except (ValueError, sqlite3.Error) as error:
        db.rollback()
        raise SystemExit(f"{error}. The output was not sent. Message #{number} stays in the inbox.")
    print(f"Sent as #{sent['queued']} to {sent['to']}.", file=sys.stderr)


def change_alerts(args, folder):
    if (args.questions is None) == (args.choice == "allow"):
        raise ValueError("Use a number of questions with alerts allow, and only there")
    if args.choice == "on":
        command = f'python "{Path(__file__).resolve()}" --me "{args.me}"'
        command += f" --scope {args.use_scope}" if args.use_scope else ""
        return dict(alerts.turn_on(folder, args.me, args.hours, args.per_hour),
                    next="This chat can now be alerted. To let its own questions alert others, the user runs this in "
                         f'their own terminal: {command} --folder "{Path(args.folder or ".").resolve()}" alerts allow 10')
    if args.choice == "off":
        alerts.turn_off(folder, args.me)
    if args.choice == "allow":
        return alerts.allow(folder, args.me, args.questions)
    return alerts.status(folder, args.me)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.set_defaults(tokens=False, max_tokens=None, compact=False, new=False, peer=None, wait=None, thread=None)
    parser.add_argument("--me", type=address, help="Your address. Required for everything except list")
    parser.add_argument("--scope", dest="use_scope", choices=list(scopes.MODES), help="Use this scope for one command")
    parser.add_argument("--folder", help="Folder that decides the inbox (default current folder)")
    actions = parser.add_subparsers(dest="action", required=True)
    inbox = actions.add_parser("inbox")
    inbox.add_argument("--from", dest="peer", type=address, help="Only mail from this session")
    scope = actions.add_parser("scope", help="Show or change which sessions share an inbox")
    scope.add_argument("choice", nargs="?", choices=list(scopes.MODES))
    scope.add_argument("--all", action="store_true", help="List every inbox on this computer")
    alert = actions.add_parser("alerts", help="Let mail alert this open chat, or show the setting")
    alert.add_argument("choice", nargs="?", choices=["on", "off", "allow"])
    alert.add_argument("questions", nargs="?", type=int, help="With allow, how many questions may send an alert")
    alert.add_argument("--hours", type=int, default=alerts.HOURS, help="With on, turn off again after this time")
    alert.add_argument("--per-hour", type=int, default=alerts.PER_HOUR, help="With on, most alerts per hour")
    models = actions.add_parser("models", help="Inspect or initialize local discussion settings")
    mode = models.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="Show the client's cached models and efforts")
    mode.add_argument("--init", nargs="?", const="current", metavar="ID", help="Pin the client selection or a listed ID")
    mode.add_argument("--profile", choices=["economy", "balanced", "performance"],
                      help="Set low, medium or high effort and keep the model")
    models.add_argument("--effort", help="Effort to save with --init")
    chat = actions.add_parser("converse", help="Run a bounded discussion between Claude, Codex or local Ollama sessions")
    chat.add_argument("--with", dest="peer", required=True, type=address)
    chat.add_argument("--cc", action="append", type=address, default=[], help="Additional named speaker")
    chat.add_argument("--agent-budget", type=int, help="Maximum posted reply tokens per speaker")
    chat.add_argument("--turns", required=True, type=int, help="Maximum total model calls")
    chat.add_argument("--budget", required=True, type=int, help="Total o200k_base message tokens including task")
    chat.add_argument("--usage-limit", type=int, help="Stop between turns at this reported provider usage")
    chat.add_argument("task", help="The question, or - to read it from standard input")
    wake = actions.add_parser("wake", help="Run one local command with a direct message on stdin")
    wake.add_argument("--from", dest="peer", required=True, type=address)
    wake.add_argument("--keep", nargs="?", type=int, const=True, metavar="HOURS",
                      help="Continue one Claude Code chat until it is idle this long (default: the idle setting)")
    idle = actions.add_parser("idle", help="Show or change how long wake --keep lets a chat be idle")
    idle.add_argument("hours", nargs="?", type=int, help=f"1-{kept.MOST_HOURS}, normally {kept.HOURS}")
    wake.add_argument("--reply", action="store_true", help="Send the command's output back as the answer")
    wake.add_argument("command", nargs=argparse.REMAINDER, help="-- executable [arguments...]")
    wake.set_defaults(new=True)
    for command in (inbox, wake):
        command.add_argument("--wait", type=int, required=command is wake,
                             help="Wait up to 1-86400 seconds for matching mail")
    actions.add_parser("sessions", help="List known callers and last activity")
    listing = actions.add_parser("list", help="Show sessions and models as text, for all clients or one")
    listing.add_argument("client", nargs="?", default="all", help="all, or a client such as claude")
    actions.add_parser("inboxes", help="List all inboxes including archived and deleted ones")
    actions.add_parser("archive", help="Hide my address from session discovery")
    restore = actions.add_parser("restore", help="Restore my inbox or a hidden thread")
    delete = actions.add_parser("delete", help="Preview recoverable removal from my view")
    delete.add_argument("--confirm", help="Confirmation code from the preview")
    for command in (restore, delete):
        command.add_argument("--thread", type=message_id)
    actions.add_parser("leave", help="Mark this address offline until its next command")
    past = actions.add_parser("history", help="Read recent sent and received messages")
    scope = past.add_mutually_exclusive_group()
    scope.add_argument("--with", dest="peer", type=address, help="Exact peer address")
    scope.add_argument("--thread", type=message_id, help="Conversation root ID")
    for command in (past, inbox):
        page = command.add_mutually_exclusive_group()
        page.add_argument("--new", action="store_true", help="Continue from this view's saved checkpoint")
        page.add_argument("--after", type=cursor_id, help="Read forward after ID without saving progress")
        if command is past:
            page.add_argument("--before", type=message_id, help="Only IDs below this message ID")
        command.add_argument("--limit", type=int, help="Page size (1-100, default 3 except thread catch-up)")
        command.add_argument("--compact", action="store_true", help="JSON rows with one header, no timestamps")
    actions.add_parser("rename", help="Move my unread mail to a new session name and forward later mail").add_argument(
        "new_name", type=address)
    send = actions.add_parser("send")
    send.add_argument("to", type=address)
    send.add_argument("--cc", action="append", type=address, help="Additional named group participant")
    send.add_argument("body", help="The message, or - to read it from standard input")
    send.add_argument("--alert", action="store_true", help="Alert the other chat, and this one when it answers")
    ack = actions.add_parser("ack", help="Mark a message handled, or claim one in a shared inbox")
    ack.add_argument("id", type=message_id)
    ending = ack.add_mutually_exclusive_group()
    ending.add_argument("--undo", action="store_true", help="Make it pending again, for its sender or whoever claimed it")
    ending.add_argument("--for", dest="hours", type=int, metavar="HOURS",
                        help="Claim it for this long only. It is pending again afterwards, unless you reply or ack")
    reply = actions.add_parser("reply")
    reply.add_argument("id", type=message_id)
    reply.add_argument("body", help="The message, or - to read it from standard input")
    for command in (send, reply):
        command.add_argument("--max-tokens", type=int, help="Reject longer bodies before sending")
    for command in (send, reply, inbox, past):
        command.add_argument("--tokens", action="store_true", help="Report o200k_base body or page tokens on stderr")
    args = parser.parse_args()
    if not args.me and args.action != "list":
        parser.error("the following arguments are required: --me")
    args.via = args.me and other_client(args.me)
    try:
        text = {"send": "body", "reply": "body", "converse": "task"}.get(args.action)
        if text and getattr(args, text) == "-":
            # Text from standard input needs no quoting. PowerShell may add a byte order mark.
            setattr(args, text, sys.stdin.buffer.read().decode("utf-8-sig").replace("\r\n", "\n").rstrip("\n"))
        if args.action in ("history", "inbox"):
            check_page(args)
        if args.action == "converse":
            check_discussion(args)
    except ValueError as error:
        parser.error(str(error))
    if args.wait is not None and not 1 <= args.wait <= 86400:
        parser.error("--wait must be between 1 and 86400 seconds")
    if args.action == "wake":
        if "|" not in args.me or "|" not in args.peer:
            parser.error("wake requires named --me and --from addresses")
        if len(args.command) < 2 or args.command[0] != "--":
            parser.error("wake needs -- followed by a local command")
        # A path is the operator's explicit choice. A bare name must come from PATH.
        program = find(args.command[1]) or (args.command[1] if Path(args.command[1]).name != args.command[1] else None)
        if not program:
            parser.error(f"{args.command[1]} was not found on PATH")
        try:
            check_arguments(program, args.command[2:])
            if args.reply:
                check_reply(args.command[2:])
            if args.keep is not None:
                args.keep = kept.idle() if args.keep is True else args.keep
                kept.check(program, args.command[2:], args.keep)
        except ValueError as error:
            parser.error(str(error))
    if args.max_tokens is not None and args.max_tokens < 1:
        parser.error("--max-tokens must be positive")
    folder = scopes.home()
    try:
        if args.action == "idle":
            print(json.dumps(dict(hours=kept.idle(args.hours))))
            return
        if args.action == "scope":
            if args.choice:
                scopes.save(args.choice)
            current = scopes.resolve(args.use_scope, args.folder)
            result = dict(scope=args.use_scope or scopes.saved() or "global", inbox=current.name, detail=current.detail)
            if args.all:
                result["inboxes"] = [dict(scope=item.scope, name=item.name, detail=item.detail) for item in scopes.everywhere()]
            print(json.dumps(result))
            if args.choice:
                print("Restart open assistant sessions so that MCP servers use this scope.", file=sys.stderr)
            return
        if args.action in ("models", "converse"):
            import model_settings
            path = folder / "models.json"
            if args.action == "models":
                now = mailboxes.lookup(scopes.resolve(args.use_scope, args.folder).folder, args.me)
                if now != args.me:
                    raise ValueError(f"{args.me} is now {now}. Use that name")
                if args.effort is not None and args.init is None:
                    parser.error("--effort requires --init")
                if args.init is not None:
                    settings = model_settings.initialize(path, args.me, args.init, args.effort)
                else:
                    if args.profile:
                        effort = model_settings.PROFILES[args.profile]
                        model_settings.save(path, model_settings.choose(path, args.me, None, effort))
                    settings = model_settings.describe(path, args.me, args.list)
                print(json.dumps(dict(address=args.me, file=str(path), **settings)))
                return
            args.profiles = model_settings.load(path)
        place = scopes.resolve(args.use_scope, args.folder)
        folder = place.folder
        if args.action == "list":
            import overview
            sys.stdout.reconfigure(encoding="utf-8")
            print(overview.text(place.name, sessions(folder), args.client))
            return
        if args.action == "sessions":
            known = sessions(folder)
            print(json.dumps(known))
            if not known:
                print(f"No session has used the inbox for {place.name} yet.", file=sys.stderr)
            return
        if args.action == "converse":
            from conversation import converse
            encoding = load_tokenizer()
            place, _ = scopes.prepare(place)
            folder = place.folder
            with open_board(folder) as db:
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
        place, new = scopes.prepare(place)
        folder = place.folder
        if new and (scopes.home() / "board.sqlite3").exists():
            print(f"Started a separate inbox for {place.name}. Earlier mail may be in the global inbox. "
                  "Add --scope global before the command to read it.", file=sys.stderr)
        if args.action == "alerts":
            with open_board(folder) as db:
                mailboxes.setup(db)
                mailboxes.check_renamed(db, args.me)
            print(json.dumps(change_alerts(args, folder)))
            return
        if args.action == "wake" and (now := mailboxes.lookup(folder, args.peer)).lower() != args.peer.lower():
            print(f"{args.peer} is now {now}. Waiting for mail from both names.", file=sys.stderr)
            args.peer = now
        guard = wake_lock(folder, args.me, args.peer) if args.action == "wake" else nullcontext()
        undo = args.action == "rename" and mailboxes.lookup(folder, args.new_name).lower() == args.me.lower()
        with guard, open_board(folder) as db:
            result = perform(db, args)
            if args.action == "rename":
                import model_settings
                try:
                    model_settings.copy(scopes.home() / "models.json", args.me, args.new_name, replace=undo)
                except (ValueError, OSError) as error:
                    result["models"] = f"The settings in models.json were not copied: {error}"
            if place.scope != "global" and args.action in ("send", "reply"):
                result["inbox"] = place.name
            if place.scope == "directory" and args.action == "inbox" and not result:
                parent = scopes.parent_inbox(args.folder)
                if parent:
                    print(f"This folder has its own inbox. To read the one for {parent}, add --folder before the "
                          "command.", file=sys.stderr)
            hint = args.action in ("inbox", "history") and not result and missing(db, args.me, place)
            if hint:
                print(hint, file=sys.stderr)
            output = render(result, args.compact)
            if args.action in ("history", "inbox") and args.tokens:
                size = len(tokenizer.encode_ordinary(output))
                print(f"page_tokens={size} encoding=o200k_base", file=sys.stderr)
            if args.compact:
                sys.stdout.reconfigure(encoding="utf-8")
            if args.action == "wake" and result:
                deliver(db, args, program, result)
            else:
                print(output, flush=True)
            if args.action in ("inbox", "history"):
                # Clear the alert first. Mail that arrives before this is counted below, later mail alerts again.
                alerts.seen(db, args.me, [row["id"] for row in result])
                mailboxes.viewed(db, args.me, result)
            more, mine = (mailboxes.waiting(db, args.me, result, args.after, args.peer)
                          if args.action == "inbox" and result else (0, 0))
            if more:
                mine = mine if "|" in args.me and mine < more else 0
                direct = f", {mine} of them addressed to you" if mine else ""
                first = " Run inbox without --new to read those first." if mine and args.new else ""
                print(f"{more} more waiting{direct}.{first} Add --limit to see more, and ack mail you have finished "
                      "with.", file=sys.stderr)
            save_progress(db, args, result)
    except (ValueError, OSError, sqlite3.Error) as error:
        text = str(error)
        if isinstance(error, PermissionError) or "unable to open database" in text or "readonly database" in text:
            text += (f". If you run in a sandbox, it may block {scopes.home()}. Ask your user to allow this command "
                     "outside the sandbox, or to connect Modelogue as an MCP server with guided_setup.py")
        parser.error(text)


if __name__ == "__main__":
    main()
