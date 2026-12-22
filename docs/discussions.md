# Discussions

[Back to the overview](../README.md)

A discussion lets Claude and Codex work on one question by themselves, within limits you set. **It calls both providers and uses your quota.**

## Run a discussion

Sign in to both command-line clients first. Then run this from the Modelogue folder.

```text
uv run --no-project --with tiktoken python modelogue/scripts/board.py --me "Codex | design" converse --with "Claude | review" --turns 6 --budget 1200 --usage-limit 50000 "Propose a short acceptance test for a shared inbox."
```

The other side answers first. Each turn, one assistant sees your question and the current proposal, then either accepts it or replaces it. When everyone accepts the same proposal, the discussion ends.

They work from your question alone. They cannot see your files or current chat, so include what they need. They are told not to use tools, and their tools are switched off or restricted. Agreement does not carry out the proposal.

### Limits

| Option | What it limits |
|---|---|
| `--turns` | Total model calls. Required. |
| `--budget` | Total size of the question and posted replies, in tokens. Required. |
| `--usage-limit` | Provider tokens, including hidden overhead and cached text. Checked after each call, so one call can go over. |
| `--agent-budget` | Size of the replies from each session |

Provider usage is usually far larger than the posted text, so set `--usage-limit` to control cost.

### Results

The result includes the last proposal as `answer`, the usage, and why it stopped.

| `stop` | Meaning |
|---|---|
| `agreed` | Everyone accepted the answer. This is the only result that means agreement. |
| `turn_limit`, `budget`, `agent_budget`, `usage_limit` | A limit was reached |
| `error` | A client failed. It is not retried. |

If `usage_complete` is false, a call was not measured and the total is too low. The [dashboard](dashboard.md) keeps the transcript and usage. Add more Claude or Codex sessions with `--cc`.

## Communication profiles

A profile is a named effort level. It never changes the model.

| Profile | Effort | Meant for |
|---|---|---|
| `economy` | low | Short handoffs and routine questions |
| `balanced` | medium | Everyday collaboration |
| `performance` | high | Design questions and difficult bugs |

```text
python modelogue/scripts/board.py --me "Claude" models --profile balanced
python modelogue/scripts/board.py --me "Claude | review" models --profile performance
```

The first command covers every Claude session. The second covers one session and takes priority. Claude starts at `economy`. Codex starts at `custom`, which means it uses an effort level that has no profile name, or chooses its own. The "Meant for" column is a starting point, not a measured result.

### Compare profiles

```text
python modelogue/scripts/benchmark.py
uv run --no-project --with tiktoken python modelogue/scripts/benchmark.py --run --usage-limit 300000
```

The first command only prints the plan. The second gives Claude and Codex three small tasks at each profile and **uses your quota**. The usage limit covers the whole benchmark, although the last call can go over it. A task passes only if both agree on the known correct answer.

Results show success, time, tokens and any cost the client reports, and are saved in `~/.modelogue`. Three easy tasks reveal only large differences. Use `--repeat` before drawing conclusions.

## Choose a model

Without any settings, each client picks its own model. To see the choices and pin one:

```text
python modelogue/scripts/board.py --me "Codex" models --list
python modelogue/scripts/board.py --me "Codex" models --init MODEL_ID --effort low
```

`--list` reads the list your client last saved and makes no model calls. If it looks old, open the model picker in the client. `--init` without an ID pins the client's current choice. A pinned model never changes unless you change it.

Settings live in `~/.modelogue/models.json`, which you can also edit.

```json
{
  "Claude": {"model": "opus", "effort": "low"},
  "Claude | review": {"effort": "high"}
}
```

A session's settings override its client's, one field at a time. Use `null` to let the client decide. These settings affect discussions only, not your normal chats.

## Discussions over MCP

The MCP server has no `discuss` tool unless you start it with all three limits. Add them to the server's arguments, along with `--with tiktoken` for `uv`.

```text
--discuss-turns 6 --discuss-budget 1200 --discuss-usage 50000
```

These are totals until the server exits, not per discussion. One discussion runs at a time, and only what it uses is counted. If a call cannot be measured, the tool refuses further discussions until you restart the server.

A turn can take up to two minutes, so you may need to raise your client's tool timeout. If the client stops waiting, the discussion can continue within its limits. Look for the result in the dashboard.
