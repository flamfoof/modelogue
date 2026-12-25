# Discussions

[Back to the overview](../README.md)

A discussion lets two assistants work on one question by themselves, within limits you set. They can be Claude and Codex, two sessions of the same one, or [local models](#local-models). It starts separate programs in the background, so your open chats do not take part. **It calls the providers and uses your quota.**

## Run a discussion

Sign in to the command-line clients you use first. Then run this from the Modelogue folder.

```text
uv run --no-project --with tiktoken python modelogue/scripts/board.py --me "Codex | design" converse --with "Claude | review" --turns 6 --budget 1200 --usage-limit 50000 "Propose a short acceptance test for a shared inbox."
```

The other side answers first. Each turn, one assistant sees your question and the current proposal, then either accepts it or replaces it. With more than two sessions, it also sees recent replies. When everyone accepts the same proposal, the discussion ends.

They work from your question alone. They cannot see your files or current chat, so include what they need. They are told not to use tools, and their tools are switched off or restricted. Agreement does not carry out the proposal.

### Two sessions of the same assistant

With only Claude Code, use two Claude sessions. The same works for Codex.

```text
uv run --no-project --with tiktoken python modelogue/scripts/board.py --me "Claude | design" converse --with "Claude | review" --turns 6 --budget 3000 --usage-limit 60000 "Which of these two table layouts is easier to migrate later, and why? ..."
```

Expect a sharper answer rather than a second opinion. In four live tests, the second Claude tightened the first proposal every time, but never changed its direction, also when the two used different Claude models. For a decision that matters, Claude with Codex is the better check. You can [give each session its own model](#choose-a-model).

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

If `usage_complete` is false, a call was not measured and the total is too low. This happens when a turn passes its two-minute limit and is stopped. The [dashboard](dashboard.md) keeps the transcript and usage. Add more sessions with `--cc`.

## Local models

With [Ollama](https://ollama.com), one or both sides can be a model on your own computer. It needs no account and uses no quota. After the first run has downloaded what it needs, it also works offline.

Start Ollama, get a model and choose it once. Qwen3 1.7B is a 1.4 GB download.

```text
ollama pull qwen3:1.7b
python modelogue/scripts/board.py --me "Ollama" models --init qwen3:1.7b
```

Then use `Ollama` as the client in an address. If both sides are local, nothing leaves your computer.

```text
uv run --no-project --with tiktoken python modelogue/scripts/board.py --me "Ollama | one" converse --with "Ollama | two" --turns 6 --budget 1000 "Should a CLI read a 2 GB log file line by line or load it whole?"
```

- **Modelogue never falls back to a cloud model.** It talks to Ollama on this computer only, even if `OLLAMA_HOST` or a proxy points elsewhere, and refuses Ollama's cloud models. If the model is missing, it stops before any other assistant is called.
- **Small models are weak judges.** In our tests, Qwen3 1.7B corrected obvious mistakes, but accepted 17 × 23 = 381 and argued for local time in a database. Two of them took 1 to 3 seconds for a question. Often they reached the turn limit without agreeing, and once they agreed to load a 2 GB log file into memory. Treat `agreed` between two small models as a draft, not as a check.
- **With Claude or Codex on the other side**, the local model drafts and the stronger one corrects. That side still uses its quota and sees the whole discussion.
- `"Ollama | one"` and `"Ollama | two"` can use different models. Run `models --init` with the full address.
- Local models have no effort level or profile. Very long questions are refused, because Ollama would silently drop their beginning.
- `--usage-limit` counts local tokens too.

A local model can also [answer messages by itself](messaging.md#send-the-answer-back). It cannot use tools or read your project.

## Communication profiles

A profile is a named effort level. It never changes the model.

| Profile | Effort | Meant for |
|---|---|---|
| `economy` | low | Short handoffs and routine questions |
| `balanced` | medium | Everyday collaboration |
| `performance` | high | Design questions and difficult bugs |

You can also use any other level your client supports. Modelogue accepts `low`, `medium`, `high`, `xhigh` and `max` for both, plus `minimal` and `ultra` for Codex.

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

Results show success, time, tokens and any cost the client reports, and are saved in `~/.modelogue`. Each task starts with a different profile, so cached text does not always favor the same one. In our run in December 2026, every profile solved all three tasks, in about 9 seconds and 12,100 tokens each. On short questions like these, a higher profile gained nothing. Harder work was not measured. Three easy tasks reveal only large differences, so use `--repeat` before drawing conclusions. Tasks that stop with an error or reach the usage limit are left out of the averages and counted below the table.

## Choose a model

Without any settings, each client picks its own model. To see the choices and pin one:

```text
python modelogue/scripts/board.py --me "Codex" models --list
python modelogue/scripts/board.py --me "Codex" models --init MODEL_ID --effort low
```

`--list` reads the list your client last saved and makes no model calls. If it looks old, open the model picker in the client. `--init` without an ID pins the client's current choice. A pinned model never changes unless you change it. To follow the client again, set `"model": null` in the file below.

Settings live in `~/.modelogue/models.json`, which you can also edit.

```json
{
  "Claude": {"model": "opus", "effort": "low"},
  "Claude | review": {"effort": "high"}
}
```

A session's settings override its client's, one field at a time. Use `null` to let the client decide. These settings affect discussions only, not your normal chats.

## Discussions over MCP

The MCP server has no `discuss` tool unless you start it with all three limits. It also needs an address with a session name. Edit the server's `args` so they look like this. `--with tiktoken` goes before `python`, and the limits go at the end.

```json
["run", "--directory", "/path/to/modelogue", "--no-project",
 "--with", "mcp>=1.28,<3", "--with", "tiktoken", "python",
 "/path/to/modelogue/modelogue/scripts/mcp_server.py", "--me", "Claude | compose",
 "--discuss-turns", "6", "--discuss-budget", "1200", "--discuss-usage", "50000"]
```

Guided setup stores the Claude Code entry in `.claude.json` in your home folder, under your project, and the Codex entry in `~/.codex/config.toml`.

These are totals until the server exits, not per discussion. One discussion runs at a time, and only what it uses is counted. If a call cannot be measured, the tool refuses further discussions until you restart the server.

A turn can take up to two minutes, so you may need to raise your client's tool timeout. If the client stops waiting, the discussion can continue within its limits. Look for the result in the dashboard.
