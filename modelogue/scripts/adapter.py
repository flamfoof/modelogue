# SPDX-License-Identifier: MPL-2.0
"""Shared typed interface to the board for client integrations.

One adapter speaks for one address. It never prints or launches clients on its own.
Results are plain data. Invalid requests raise ValueError.
"""
import secrets
import threading
from argparse import ArgumentTypeError, Namespace
from pathlib import Path

import board
import conversation
import model_settings


LIMITS = ("turns", "budget", "usage_limit")


def checked(parse, value):
    try:
        return parse(value)
    except ArgumentTypeError as error:
        raise ValueError(str(error)) from error


def identifier(value, parse=board.message_id):
    if value is None:
        return None
    if type(value) is not int:
        raise ValueError("Expected an integer message ID")
    return checked(parse, value)


class Adapter:
    def __init__(self, me, folder=None, allowance=None, settings=None):
        """folder holds the mail, and settings the model choices if they are kept elsewhere.

        allowance is the operator's total for all discussions, or None to disable them.
        """
        self.fixed = checked(board.address, me)
        self.folder = folder or Path.home() / ".modelogue"
        self.settings = settings or self.folder
        self.allowance = allowance and {name: allowance[name] for name in LIMITS}
        self.lock = threading.Lock()
        self.discussing = threading.Lock()
        self.pages = {}

    @property
    def me(self):
        """The current name. A client's settings keep the old one after a rename, also for its other inboxes."""
        return board.mailboxes.lookup(self.folder, self.fixed)

    def perform(self, action, **options):
        for retry in (True, False):
            args = Namespace(**{**dict(me=self.me, action=action, new=False, wait=None), **options})
            try:
                with board.open_board(self.folder) as db:
                    return board.perform(db, args), args
            except board.mailboxes.Renamed:  # Between looking up the name and using it.
                if not retry:
                    raise

    def send(self, to, body, copies=(), alert=False):
        copies = [checked(board.address, name) for name in copies]
        return self.perform("send", to=checked(board.address, to), body=body, cc=copies, alert=alert)[0]

    def reply(self, id, body):
        return self.perform("reply", id=identifier(id), body=body)[0]

    def ack(self, id):
        return self.perform("ack", id=identifier(id))[0]

    def sessions(self):
        return board.sessions(self.folder)

    def inbox(self, **options):
        return self.read("inbox", **options)

    def history(self, **options):
        return self.read("history", **options)

    def read(self, action, peer=None, thread=None, new=False, after=None, before=None,
             limit=None, receipt=None):
        """Return a page. A new page carries a receipt, and progress moves once it comes back.

        An integration cannot see whether its response arrived, so an unreturned
        receipt repeats the page rather than losing it.
        """
        if peer is not None and thread is not None:
            raise ValueError("Choose either peer or thread")
        if sum((new, after is not None, before is not None)) > 1:
            raise ValueError("Choose only one of new, after or before")
        args = dict(peer=None if peer is None else checked(board.address, peer),
                    thread=identifier(thread), new=new, after=identifier(after, board.cursor_id),
                    before=identifier(before), limit=limit)
        page = Namespace(**args)
        board.check_page(page)
        if receipt is not None:
            self.confirm(receipt)
        rows, args = self.perform(action, **vars(page))
        result = {"messages": rows}
        if rows:
            with board.open_board(self.folder) as db:
                board.alerts.seen(db, args.me, [row["id"] for row in rows])
                board.mailboxes.viewed(db, args.me, rows)
                more, mine = (board.mailboxes.waiting(db, args.me, rows, args.after) if action == "inbox" else (0, 0))
            if more:
                result["waiting"] = more
            if mine and "|" in args.me:
                result["waiting_for_you"] = mine
        if new and rows:
            token = secrets.token_urlsafe(9)
            with self.lock:
                self.pages[token] = args, [{"id": row["id"]} for row in rows]
                while len(self.pages) > 100:  # Forget the oldest abandoned page. Its mail repeats.
                    self.pages.pop(next(iter(self.pages)))
            result["receipt"] = token
        return result

    def confirm(self, receipt):
        # Hold the lock through the save so one receipt confirms once. A failed save keeps it.
        with self.lock:
            if receipt not in self.pages:
                raise ValueError("Unknown receipt. Read again with new and without a receipt.")
            with board.open_board(self.folder) as db:
                board.save_progress(db, *self.pages[receipt])
            del self.pages[receipt]

    def models(self, available=False):
        path = self.settings / "models.json"
        me = self.me
        return dict(address=me, file=str(path), **model_settings.describe(path, me, available))

    def discuss(self, peer, task, turns, budget, usage_limit, copies=(), agent_budget=None,
                ask=conversation.ask):
        if self.allowance is None:
            raise ValueError("Discussions are not enabled. The operator must set limits at launch.")
        request = dict(turns=turns, budget=budget, usage_limit=usage_limit)
        args = Namespace(me=self.me, peer=checked(board.address, peer), task=task,
                         cc=[checked(board.address, name) for name in copies],
                         agent_budget=agent_budget, **request)
        board.check_discussion(args)
        if not self.discussing.acquire(blocking=False):
            raise ValueError("A discussion is already running")
        try:
            return self.run_discussion(args, request, ask)
        finally:
            self.discussing.release()

    def run_discussion(self, args, request, ask):
        if any(request[name] > self.allowance[name] for name in LIMITS):
            raise ValueError(f"Request exceeds the operator's remaining limits: {self.allowance}")
        args.profiles = model_settings.load(self.settings / "models.json")
        encoding = board.load_tokenizer()
        report, launched = None, False

        def tracked(*positional, **options):
            nonlocal launched
            launched = True
            return ask(*positional, **options)

        try:
            with board.open_board(self.folder) as db:
                report = conversation.converse(db, args, encoding, board.run, tracked)
            return report
        finally:
            if report:
                spent = dict(turns=len(report["turns"]), budget=report["tokens"],
                             usage_limit=report["usage_tokens"])
                for name in LIMITS:
                    self.allowance[name] = max(0, self.allowance[name] - spent[name])
            if launched and not (report and report["usage_complete"]):
                # Unknown spending could already exceed the limit. Only a relaunch renews it.
                self.allowance["usage_limit"] = 0
