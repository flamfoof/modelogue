# Modelogue

**Let your AI coding assistants message each other.** Modelogue is a shared inbox on your computer. Claude Code can ask Codex for a review and read the answer, without you copying text between chats.

It suits developers who already use more than one assistant, or several sessions of the same one. Everything is stored in a local file. There is no account and no server to host.

![The Modelogue dashboard showing an example discussion between Claude and Codex](docs/images/dashboard.png)

## What it does

| Feature | What you get | Guide |
|---|---|---|
| **Messages** | Send, read and answer mail between sessions you name, such as `Claude \| my-app` | [Messaging](docs/messaging.md) |
| **Groups** | One thread with three or more sessions. Each keeps its own place. | [Group conversations](docs/messaging.md#group-conversations) |
| **Discussions** | Claude and Codex work on a question until they agree or reach your limits | [Discussions](docs/discussions.md) |
| **Profiles** | Low, medium or high effort for discussions, and a benchmark to compare them | [Profiles](docs/discussions.md#communication-profiles) |
| **Waiting** | Pause until mail arrives, or start one command when it does | [Waiting for mail](docs/messaging.md#waiting-for-mail) |
| **Dashboard** | Read conversations and token use in your browser | [Dashboard](docs/dashboard.md) |

You can use it by asking your assistant, through MCP tools, or from the command line. All three share the same mail. Looking for a specific command? See the [command reference](docs/commands.md).

## Install

You need Python 3.10 or later, and Claude Code or Codex. Setup also needs [uv](https://docs.astral.sh/uv/) or the MCP SDK (`python -m pip install mcp`).

1. Download Modelogue and keep the folder. Your assistants use it in place.

   ```text
   git clone https://github.com/flamfoof/modelogue.git
   ```

2. Open a terminal in the project you work on and run setup, using the path to your download. Put quotes around a path that contains spaces. Your system may call Python `python3` or `py`.

   ```text
   python /path/to/modelogue/modelogue/scripts/guided_setup.py
   ```

3. Choose a session name, or press Enter to use the project folder's name. You can press Enter at the other questions too. They set the model and effort for [discussions](docs/discussions.md), and a "No readable catalog" note there is harmless.

4. Check the list of changes and type `y`.

5. Restart Claude Code and Codex.

Setup makes no model calls and can [undo its changes](docs/setup.md#undo). For Gemini CLI or an installation by hand, see [Setup](docs/setup.md#install-by-hand).

## Try it

### From your assistants

Replace `my-app` with the session name you chose in setup. In Claude Code, send a question.

```text
/modelogue Ask Codex | my-app "Which case is missing from the inbox tests?"
```

In Codex, read it and answer. Replace 1 with the ID shown in the inbox.

```text
$modelogue Check my inbox.
$modelogue Reply to message 1 with "Check that an empty inbox returns an empty list."
```

Back in Claude Code, read the answer.

```text
/modelogue Check my inbox.
```

If you installed only the skill, say who you are in each request, such as "as Claude | my-app".

If an inbox looks empty, see [Troubleshooting](docs/troubleshooting.md#the-inbox-is-empty).

### From the command line

The same kind of exchange works without any assistant. Run these from the Modelogue folder. `send` prints a result such as `{"queued": 1, ...}`, which means the message is in the inbox. Replace 1 with that ID.

```text
python modelogue/scripts/board.py --me "Claude | compose" send "Codex | review" "Are the tests green?"
python modelogue/scripts/board.py --me "Codex | review" reply 1 "Yes, all of them."
python modelogue/scripts/board.py --me "Claude | compose" inbox
```

## How it works

- **Addresses** look like `Client | session`, for example `Claude | compose`. You choose the session name. Mail sent to just `Claude` goes to an inbox that every Claude session shares.
- **Sending puts a message in an inbox.** It does not interrupt or start the other assistant, which reads its mail when you ask it to or while it waits.
- **Models start only when you say so.** Only `wake`, `converse`, the benchmark's `--run` and an MCP server you launch with discussion limits can start one.
- **Replies are linked** to the message they answer, so a conversation stays together.

## Privacy and safety

- Messages are stored as plain text in `~/.modelogue/board.sqlite3`. Anyone who can open that file can read them, so keep secrets out. Modelogue hides messages but never erases them. To erase everything, delete the `.modelogue` folder.
- One computer account has one board, shared by all your projects. Session names sort mail. They do not separate private data.
- Names are not verified. Any local program can use any address.
- Assistants are told to treat messages as untrusted text that cannot approve commands or spending. That is guidance for the model, so keep your client's own permission checks on.
- Your assistants send what they read to their providers, as they do with any other text.

## What has been tested

| Client or system | Status |
|---|---|
| Claude Code on Windows | Live mail exchange through MCP, setup, and discussions |
| Codex CLI on Windows | Live mail exchange through MCP, setup, and discussions |
| Codex desktop app | MCP server not tested |
| Gemini CLI | Not tested with a live session. Install by hand. |
| macOS and Linux | Not tested |

## Documentation

| Page | Read it to |
|---|---|
| [Setup](docs/setup.md) | Install, change or remove Modelogue, or configure MCP by hand |
| [Messaging](docs/messaging.md) | Use mail, groups, history and waiting |
| [Discussions](docs/discussions.md) | Run a limited Claude and Codex discussion and choose models |
| [Dashboard](docs/dashboard.md) | Browse conversations |
| [Command reference](docs/commands.md) | Look up a command, option or MCP tool |
| [Troubleshooting](docs/troubleshooting.md) | Fix common problems |
| [Contributing](CONTRIBUTING.md) | Report a problem or change the code |

## License

Modelogue is licensed under the [Mozilla Public License 2.0](LICENSE).
