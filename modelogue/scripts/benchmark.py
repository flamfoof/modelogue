# SPDX-License-Identifier: MPL-2.0
"""Compare communication profiles on repeatable Claude and Codex handoffs.

Prints a plan by default. Model calls need --run and a total --usage-limit.
Each run uses a disposable board and the models in ~/.modelogue/models.json.
"""
import argparse
import json
import re
import statistics
import sys
import tempfile
import time
from argparse import Namespace
from collections import namedtuple
from datetime import datetime, timezone
from pathlib import Path

import board
import conversation
import model_settings


ME, PEER = "Codex | bench", "Claude | bench"
KINDS = ("input", "cache_read", "cache_write", "output")
Task = namedtuple("Task", "name prompt answer")
# Exact answers keep scoring free of model judgment.
TASKS = (
    Task("schedule", "Find the longest slot when all three people are free. "
         "A is free 09:00-11:30 and 13:00-15:00. B is free 10:45-12:00 and 14:15-16:00. "
         "C is free 08:00-11:15 and 14:00-14:50. Answer as HH:MM-HH:MM.", "14:15-14:50"),
    Task("off-by-one", "This Python should return every run of n consecutive items. "
         "def runs(xs, n): return [xs[i:i+n] for i in range(len(xs) - n)] "
         "Which run is missing from runs([1, 2, 3, 4], 2)? Answer as a Python list.", "[3, 4]"),
    Task("blockers", "Release items are 1 tests, 2 docs, 3 tag, 4 publish. Tag needs 1 and 2. Publish needs 3. "
         "Ana finished 1. Ben finished 2, then reopened it. Which item numbers can be worked on now? "
         "Answer with numbers separated by commas.", "2"),
)
RULE = " End every proposal with one line in the form ANSWER: value."


def passed(task, text):
    """Compare the last answer line, ignoring spacing, Markdown and dash style."""
    def plain(value):
        return re.sub(r"[\u2010-\u2015\u2212]", "-", re.sub(r"[\s*`]", "", value)).rstrip(".")

    answers = re.findall(r"^[\s*`]*ANSWER:(.*)$", text or "", re.MULTILINE)
    return bool(answers) and plain(answers[-1]) == plain(task.answer)


def measure(task, profile, args, remaining, profiles, encoding, ask):
    """Run one handoff and return its result row."""
    seconds, turns = [], []

    def timed(*positional, **options):
        turns.append(options["turn"])
        start = time.monotonic()
        try:
            return ask(*positional, **options)
        finally:
            seconds.append(time.monotonic() - start)

    effort = model_settings.PROFILES[profile]
    chosen = {name.lower(): dict(model_settings.resolve(profiles, name), effort=effort) for name in (ME, PEER)}
    request = Namespace(me=ME, peer=PEER, cc=[], task=task.prompt + RULE, turns=args.turns, budget=args.budget,
                        usage_limit=remaining, agent_budget=None, profiles=chosen)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        with board.open_board(Path(folder)) as db:
            try:
                report = conversation.converse(db, request, encoding, board.run, timed)
            except KeyboardInterrupt:
                # Finished calls already cost tokens, so keep what is known about them.
                report = dict(stop="interrupted", turns=turns, answer=None, tokens=None, usage_complete=False,
                              usage_tokens=sum(turn.get("usage_tokens") or 0 for turn in turns))
    measured = [turn["usage"] for turn in report["turns"] if turn.get("usage")]
    costs = [turn["reported_cost_usd"] for turn in report["turns"] if "reported_cost_usd" in turn]
    return dict(task=task.name, profile=profile, stop=report["stop"], error=report.get("error"),
                passed=report["stop"] == "agreed" and passed(task, report["answer"]),
                calls=len(report["turns"]), seconds=round(sum(seconds), 1), posted_tokens=report["tokens"],
                usage={kind: sum(usage[kind] for usage in measured) for kind in KINDS},
                usage_tokens=report["usage_tokens"], usage_complete=report["usage_complete"],
                reported_cost_usd=sum(costs) if costs else None,
                requested={turn["speaker"]: turn["requested"] for turn in report["turns"]})


def summarize(rows):
    print(f"{'profile':<12}{'passed':>8}{'seconds':>9}{'fresh':>9}{'cached':>9}{'written':>9}{'output':>8}{'usd':>9}")
    # Failed or cut-off handoffs have partial usage, which would make a profile look cheap.
    complete = [row for row in rows if row["usage_complete"] and row["stop"] not in ("error", "usage_limit")]
    for profile in dict.fromkeys(row["profile"] for row in complete):
        group = [row for row in complete if row["profile"] == profile]
        costs = [row["reported_cost_usd"] for row in group if row["reported_cost_usd"] is not None]
        average = [round(statistics.mean(row["usage"][kind] for row in group)) for kind in KINDS]
        print(f"{profile:<12}{sum(row['passed'] for row in group):>5}/{len(group):<2}"
              f"{statistics.median(row['seconds'] for row in group):>9.1f}"
              f"{average[0]:>9}{average[1]:>9}{average[2]:>9}{average[3]:>8}"
              + (f"{statistics.mean(costs):>9.4f}" if costs else f"{'n/a':>9}"))
    skipped = len(rows) - len(complete)
    if skipped:
        print(f"Left out {skipped} incomplete handoff{'s' if skipped > 1 else ''}. See the saved results.")
    print("Seconds are medians per handoff and tokens are averages. Cost covers only clients that report it.")


def benchmark(args, ask):
    profiles = list(dict.fromkeys(args.profile or model_settings.PROFILES))
    if min(args.turns, args.budget, args.repeat) < 1 or (args.usage_limit is not None and args.usage_limit < 1):
        raise ValueError("Limits must be positive")
    if args.turns < 2:
        raise ValueError("Agreement needs at least 2 turns")
    # Interleave profiles so an early stop still leaves comparable groups. Rotate them because
    # a provider can cache the shared prompt, which favors whichever profile runs later.
    runs = []
    for index, task in enumerate(TASKS * args.repeat):
        shift = index % len(profiles)
        runs += [(task, profile) for profile in profiles[shift:] + profiles[:shift]]
    print(f"{len(runs)} handoffs, at most {len(runs) * args.turns} model calls. "
          f"Profiles: {', '.join(profiles)}. Tasks: {', '.join(task.name for task in TASKS)}.")
    if not args.run:
        print("Plan only. Add --run and a total --usage-limit to call Claude and Codex.")
        return
    if args.usage_limit is None:
        raise ValueError("--run needs --usage-limit, the total provider tokens for the whole benchmark")
    folder = Path.home() / ".modelogue"
    output = args.output or folder / f"benchmark-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
    if output.exists():
        raise ValueError(f"{output} already exists")
    # Find every problem that needs no model before the first call.
    settings = model_settings.load(folder / "models.json")
    for name in (PEER, ME):
        client = name.split(" | ")[0].lower()
        if not conversation.find(client):
            raise ValueError(f"{client} was not found on PATH")
        for profile in profiles:
            model_settings.choose(folder / "models.json", name, None, model_settings.PROFILES[profile])
    encoding = board.load_tokenizer()
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    output.open("x").close()
    rows, remaining, failed = [], args.usage_limit, False
    for task, profile in runs:
        row = measure(task, profile, args, remaining, settings, encoding, ask)
        rows.append(row)
        # Save after every handoff. Interrupted runs already cost tokens.
        output.write_text(json.dumps(dict(turns=args.turns, budget=args.budget, usage_limit=args.usage_limit,
                                          runs=rows), indent=2) + "\n", encoding="utf-8")
        print(f"{task.name} {profile}: {'passed' if row['passed'] else 'failed'}, {row['stop']}, "
              f"{row['usage_tokens']} tokens" + (f", {row['error']}" if row["error"] else ""), flush=True)
        remaining -= row["usage_tokens"]
        failed = row["stop"] in ("error", "interrupted") or not row["usage_complete"]
        if failed or remaining <= 0:
            if len(rows) < len(runs):
                reason = "Interrupted" if row["stop"] == "interrupted" else "Stopped early"
                print(f"{reason} after {len(rows)} of {len(runs)} handoffs.")
            break
    summarize(rows)
    print(f"Saved {output}")
    return failed


def main(argv=None, ask=conversation.ask):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run", action="store_true", help="Make the planned model calls")
    parser.add_argument("--usage-limit", type=int, help="Total provider tokens. The last call can exceed it.")
    parser.add_argument("--profile", action="append", choices=list(model_settings.PROFILES), help="Repeatable")
    parser.add_argument("--turns", type=int, default=4, help="Maximum calls per handoff (default 4)")
    parser.add_argument("--budget", type=int, default=600, help="Posted o200k_base tokens per handoff (default 600)")
    parser.add_argument("--repeat", type=int, default=1, help="Times to run each task and profile")
    parser.add_argument("--output", type=Path, help="New JSON results file (default in ~/.modelogue)")
    args = parser.parse_args(argv)
    try:
        return 1 if benchmark(args, ask) else 0
    except (ValueError, OSError) as error:
        print(f"Benchmark stopped: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
