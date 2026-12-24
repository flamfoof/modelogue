# Examples

[Back to the overview](../README.md)

Six ways to use Modelogue, with what to type and what to expect, and then [what to avoid](#what-to-avoid). They assume that you [ran setup](../README.md#install) and that your session name is `my-app`. In Codex, write `$modelogue` instead of `/modelogue`.

## What to expect in general

- **You still start the other chat.** Sending puts a message in an inbox. The other chat reads it when you tell it to, when it waits for mail, or when an [alert](messaging.md#alert-an-open-chat) reaches it.
- **Only the message travels.** The other chat does not see your conversation or files. If it is open in the same project, it can read the files itself.
- **It does not make models cheaper.** Mail itself uses no model, but each chat that reads and answers uses your quota. You save when a fresh or already informed chat replaces a long one.
- **Your client still asks for permission** as usual, so a worker you leave alone can get stuck or skip a check. Read its report. A message can never approve anything.
- **Check the result** as you would check any other work of an assistant.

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

**Expect** the new chat to know this message and the project, and nothing else. Commit first, and read the handoff before you close the old chat. What it leaves out is lost to the new one.

## Get a second opinion

**When:** before you merge, or when you are not sure about a design.

```text
/modelogue Ask Codex | my-app to review the last commit for mistakes. Say what it should do, what you tested, and that you want findings with file and line.
```

Then tell Codex to check its inbox and answer, and tell Claude to read the answer.

**Expect** a list of findings, and some of them can be wrong. In a test project, a reviewer that only read one commit found two ways to lose data, both real. Saying what was *not* tested helps the reviewer look in the right place. Prefer another assistant to a second session of the same one, because it makes different mistakes.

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

Then start one or more workers:

```text
/modelogue You are Claude | worker-1. Take the jobs from Claude | my-app in the shared Claude inbox one at a time: claim the job with ack --for 2, fix it, run the tests, commit, and reply with one line. Stop when none are left.
```

**Expect** each job to go to one worker, and to come back after two hours if that worker stopped. In a test, two workers fixed six bugs and none twice. Give each worker its own Git worktree, or they will change the same files. All worktrees of a project share one inbox. More workers finish sooner, but do not save tokens. To split a *single* job, use [one session with subagents](../README.md#when-it-helps) instead.

## Settle one question

**When:** you have a clear question with a few possible answers, and want it argued out without you.

```text
uv run --no-project --with tiktoken python modelogue/scripts/board.py --me "Claude | design" converse --with "Codex | review" --turns 6 --budget 3000 --usage-limit 60000 "We store times as text in local time. Should we move to UTC now or at the next schema change? ..."
```

**Expect** one agreed proposal after a few turns, or a stop at your limits. Either way, you can read it on the [dashboard](dashboard.md). They see only your question, so put the facts into it. Agreement is not proof, and nothing is carried out. See [Discussions](discussions.md) for the limits.

Run this command and the next one in your project folder, with the full path to `board.py`.

## Leave a note from a script

**When:** a nightly test, a backup or another scheduled job fails.

```text
python modelogue/scripts/board.py --me "Cron | nightly" send "Claude | my-app" "Nightly tests failed in test_import."
```

**Expect** the message to wait until you open a chat and have it check its inbox. It uses no model. Keep secrets out of the text. See [Mail from scripts](messaging.md#mail-from-scripts).

## Ask for better messages

The message decides how good the answer is. Whatever you use it for, have your assistant include:

1. What you want back, and in what form.
2. Where to look: files, a commit or a branch.
3. What is already decided and must not change.
4. What was tested, and what was not.

## What to avoid

### Do not

These can leak data, damage work or spend your quota.

| Do not | Because | Instead |
|---|---|---|
| Put passwords, keys or customer data in a message | Mail is stored as plain text, and `delete` only hides it | Say where the secret is kept, never what it is |
| Tell an assistant to do whatever its mail says | Names are not verified, so any local program can write as anyone | Name the sender and the task, and keep your client's permission checks on |
| Give a `wake` command wide permissions or switch off its permission checks | Whoever can write to that inbox could then act through it | Keep `--tools ""`, or allow only what the task needs |
| Let several workers change files in one folder | They overwrite each other's work | Give each worker its own Git worktree |
| Use `wake` with Antigravity | It ignores the message on its input and may answer other mail | Tell the Antigravity chat to check its inbox |

### Not suggested

These work, but usually disappoint.

| Not suggested | Because | Instead |
|---|---|---|
| Splitting one job between sessions of the same assistant | It used over three times the tokens in [our comparison](../README.md#when-it-helps), without a better result | One session with its own subagents |
| Checking for mail again and again | Each check is another step in which the chat reads itself again | One long wait, such as `inbox --new --wait 280` |
| Waiting for a whole group when you need one answer | Every message from anyone ends the wait | Add `--from "Claude \| lead"` |
| Using one session name for two open chats | They share an inbox, and one can handle mail meant for the other | A name for each chat |
| Pasting whole files or logs into a message | It costs tokens in every chat that reads it, and the copy gets old | Name the file, commit or branch |
| Claiming a job with a plain `ack` | It stays claimed if the worker stops | `ack 12 --for 2` |
| Taking silence for a yes | The other chat may never have looked | Check `seen_by` in `history`, or *Seen by* on the dashboard |
| Taking an agreement between assistants as proof | Two sessions of the same one agree easily, and neither sees your files | Check the facts, or ask a different assistant |
| Using Modelogue for something one chat can do now | Every extra chat needs time and tokens to get started | Just ask that chat |
