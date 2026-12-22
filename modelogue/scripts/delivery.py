# SPDX-License-Identifier: MPL-2.0
"""Loopback notifications are hints. Mail stays in SQLite."""
import hashlib
import os
import socket
import sqlite3
import time
from contextlib import contextmanager, suppress


@contextmanager
def wake_lock(folder, me, peer):
    """Hold a per-route OS lock through child exit and checkpoint, without locking mail."""
    key = hashlib.sha256(f"{me}\0{peer}".lower().encode()).hexdigest()
    with (folder / f"wake-{key}.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ValueError(f"Cannot acquire wake lock for {me} from {peer}: {error}") from error
        yield


def notify(db, recipient):
    # The message already committed. A failed hint must not encourage a duplicate send.
    with suppress(sqlite3.Error):
        ports = db.execute("""SELECT port FROM listeners
            WHERE expires > ? AND (address = ? OR model = ?)""",
            (time.time(), recipient, recipient))
        for port, in ports:
            with suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.sendto(b"!", ("127.0.0.1", port))


def wait_for_mail(db, args, read):
    deadline = time.monotonic() + args.wait
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        model = args.me.split(" | ")[0] if args.action == "inbox" else None
        # Subscribe before checking queued mail so a concurrent send cannot be missed.
        with db:
            db.execute("DELETE FROM listeners WHERE expires <= ?", (time.time(),))
            db.execute("INSERT OR REPLACE INTO listeners VALUES (?, ?, ?, ?)",
                       (port, args.me, model, time.time() + args.wait))
        try:
            while True:
                with db:
                    rows = read(db, args)
                remaining = deadline - time.monotonic()
                if rows or remaining <= 0:
                    return rows
                # Bound recovery time for a lost packet or an older writer.
                sock.settimeout(min(remaining, 30))
                with suppress(socket.timeout):
                    sock.recv(65535)
        finally:
            with db:
                db.execute("DELETE FROM listeners WHERE port = ?", (port,))
