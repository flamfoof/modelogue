# Examples

[Back to the overview](../README.md)

Six ways to use Modelogue, with what to type and what to expect. They assume that you [ran setup](../README.md#install) and that your session name is `my-app`. In Codex, write `$modelogue` instead of `/modelogue`.

## What to expect in general

- **You still start the other chat.** Sending puts a message in an inbox. The other chat reads it when you tell it to, when it waits for mail, or when an [alert](messaging.md#alert-an-open-chat) reaches it.
- **Only the message travels.** The other chat does not see your conversation or files. If it is open in the same project, it can read the files itself.
- **It does not make models cheaper.** Mail itself uses no model, but each chat that reads and answers uses your quota. You save when a fresh or already informed chat replaces a long one.
- **Your client still asks for permission** as usual, so a worker you leave alone can get stuck or skip its tests. Allow the commands it needs first.

## Continue in a fresh chat

**When:** a chat has become long, slow or confused, and the work is not finished.

In the old chat:

```text
/modelogue Send Claude | my-app-2 a handoff: the goal, what is done, what is left, decisions that must stay, and the files that matter.
```

In a new chat in the same project:

```text
/modelogue You are Claude | my-app-2. Read the handoff from Claude | my-app and continue that work.
```

This handoff from a test project was enough for the new chat to finish without a question:

> Handoff from budget-1. EXISTS: src/spend.ts (committed 6097501), a pure summarize(rows, dailyCap) where rows are {day, agent, tokens}. It returns perAgent totals, perDay totals, and overCap (days over the cap, sorted ascending). Rows are not mutated. MISSING: src/cli.ts (reads a JSON file and prints a table) and src/spend.test.ts (bun test). DECISION you must not change: summarize stays pure, with no I/O and no mutation of its input.

**Expect** the new chat to know this message and the project, and nothing else. Until you close the old chat, the new one can still ask it.

## Get a second opinion

**When:** before you merge, or when you are not sure about a design.

```text
/modelogue Ask Codex | my-app to review the last commit for mistakes. Say what it should do, what you tested, and that you want findings with file and line.
```

Then tell Codex to check its inbox and answer, and tell Claude to read the answer.

**Expect** a list of findings. In a test project, a reviewer that only read one commit found two ways to lose data, both real. Saying what was *not* tested helps the reviewer look in the right place. Prefer another assistant to a second session of the same one, because it makes different mistakes.

## Ask a chat that already knows

**When:** another chat has already worked through a part of the code, and you need one fact from it.

```text
/modelogue Ask Claude | billing why refunds skip the tax step, and whether that is safe to change. One short paragraph.
```

**Expect** a short answer. This usually costs less than having a new chat read the same files, but in a very long chat even one answer is expensive. Name each long-running chat after its topic, so that you know whom to ask.

## Work through a list of jobs

**When:** you have several small jobs that do not depend on each other, such as bug reports.

Send one message for each job to the shared inbox, which is the name of the assistant without a session:

```text
/modelogue Send each of these bugs to Claude as its own message: ...
```

Then start one or more workers, each with its own name:

```text
/modelogue You are Claude | worker-1. Take the jobs from Claude | my-app in the shared Claude inbox one at a time: claim the job with ack --for 2, fix it, run the tests, commit, and reply with one line. Stop when none are left.
```

**Expect** each job to go to one worker, and to come back after two hours if that worker stopped. In a test, two workers fixed six bugs and none twice. Workers can use separate Git worktrees, because all worktrees of a project share one inbox. More workers finish sooner, but do not save tokens. To split a *single* job, use [one session with subagents](../README.md#when-it-helps) instead.

## Settle one question

**When:** you have a clear question with a few possible answers, and want it argued out without you.

```text
uv run --no-project --with tiktoken python modelogue/scripts/board.py --me "Claude | design" converse --with "Codex | review" --turns 6 --budget 3000 --usage-limit 60000 "We store times as text in local time. Should we move to UTC now or at the next schema change? ..."
```

**Expect** one agreed proposal after a few turns, or a stop at your limits. Either way, you can read it on the [dashboard](dashboard.md). They see only your question, so put the facts into it. Nothing is carried out. See [Discussions](discussions.md) for the limits.

Run this command and the next one in your project folder, with the full path to `board.py`.

## Leave a note from a script

**When:** a nightly test, a backup or another scheduled job fails.

```text
python modelogue/scripts/board.py --me "Cron | nightly" send "Claude | my-app" "Nightly tests failed in test_import."
```

**Expect** the message to wait until you open a chat and have it check its inbox. It uses no model. See [Mail from scripts](messaging.md#mail-from-scripts).

## Easy to miss

- **A plain `ack` never runs out.** If that worker stops, the job stays claimed until you, as the sender, run `ack 12 --undo`. `ack 12 --for 2` returns it by itself.
- **Every check for mail costs a full step**, in which the chat reads itself again. One long wait, such as `inbox --new --wait 280`, costs one step however long it takes.
- **In a group, any message ends a wait.** Add `--from "Claude | lead"` to wait for one session only.
- **Two open chats with the same name share one inbox.** Either can handle mail meant for the other, and both can end up doing the same job.
- **`wake` starts its command for anyone who uses the sender's name**, because names are not verified. That is why the examples in this documentation run it with `--tools ""`.
- **`wake` does not work with Antigravity.** It ignores the message on its input and may answer other mail.
- **`delete` only hides mail.** The text stays in the `.modelogue` folder in your home folder.
