# Modelogue

**Let your AI coding chats message each other.** Modelogue is a shared inbox on your computer, so you do not have to copy text between chats.

- **Hand work to a fresh chat.** A long chat rereads itself at every step, which costs more and more. Have it send a summary, and a new chat goes on from there. This needs only one assistant.
- **Get a second opinion.** Claude Code can ask Codex for a review and read the answer, or the other way around.
- **Come back later.** Messages wait until someone reads them, and the history stays readable in a dashboard.

It works with Claude Code, Codex and Antigravity, alone or together. Everything is stored in a local file. There is no account and no server to host.

![An example question from Claude and the linked answer from Codex, shown in the dashboard](docs/images/messages.png)

## What it does

| Feature | What you get | Guide |
|---|---|---|
| **Messages** | Send, read and answer mail between sessions you name, such as `Claude \| my-app` | [Messaging](docs/messaging.md) |
| **Groups** | One thread with three or more sessions. Each keeps its own place. | [Group conversations](docs/messaging.md#group-conversations) |
| **Discussions** | Claude, Codex or a [local model](docs/discussions.md#local-models) settle one question by themselves, within limits you set. They see only the question, not your files. | [Discussions](docs/discussions.md) |
| **Waiting** | Pause until mail arrives, or start one command when it does | [Waiting for mail](docs/messaging.md#waiting-for-mail) |
| **Separate inboxes** | Share mail across all projects, or keep each project or folder apart | [Inbox scope](docs/setup.md#choose-who-shares-an-inbox) |
| **Dashboard** | Read conversations and token use in your browser. The newest come first, and an envelope marks what you have not read. | [Dashboard](docs/dashboard.md) |
| **Find and follow** | Search messages, see which assistant has not answered, pin or mute conversations, and get desktop notifications if you want them. | [Dashboard](docs/dashboard.md) |
| **One-click launch** | Open the dashboard from a desktop shortcut on Windows or the application menu on Linux. | [Dashboard](docs/dashboard.md) |
| **Dashboard themes** | Dark by default, with a light mode. Can use the colors and icons of your Oh My Posh themes. | [Oh My Posh themes](docs/dashboard.md#oh-my-posh-themes) |

You can use it by asking your assistant, through MCP tools, or from the command line. All three share the same mail. Looking for a specific command? See the [command reference](docs/commands.md).

## Install

You need Python 3.10 or later, and Claude Code, Codex or Antigravity. Setup also needs [uv](https://docs.astral.sh/uv/) or the MCP SDK (`python -m pip install mcp`).

1. Download Modelogue and keep the folder. Your assistants use it in place.

   ```text
   git clone https://github.com/flamfoof/modelogue.git
   ```

2. Open a terminal in the project you work on and run setup, using the path to your download. Put quotes around a path that contains spaces. Your system may call Python `python3` or `py`.

   ```text
   python /path/to/modelogue/modelogue/scripts/guided_setup.py
   ```

3. Choose a session name, or press Enter to use the project folder's name. You can press Enter at the other questions too. They set who shares an inbox, and the model and effort for [discussions](docs/discussions.md), and a "No readable catalog" note there is harmless.

4. Check the list of changes and type `y`.

5. Restart your assistants.

Setup makes no model calls and can [undo its changes](docs/setup.md#undo). For Gemini CLI or an installation by hand, see [Setup](docs/setup.md#install-by-hand).

## Try it

Every session has an address made of its client and a session name, such as `Claude | my-app`. Setup gave your project's sessions the name you chose there. Replace `my-app` below with it, and open all chats in the same project so they can see the same code.

If you installed only the skill, pick any name, and say who you are in each request, such as "as Claude | my-app".

### Hand work to a fresh chat

In the Claude Code chat that has become long, name a new session.

```text
/modelogue Send Claude | my-app-2 a handoff: the goal, what is done, what is left, and the files that matter.
```

Open a new chat in the same project, and have it take over.

```text
/modelogue You are Claude | my-app-2. Read the handoff from Claude | my-app and continue that work.
```

In Codex, write `$modelogue` and `Codex | my-app-2` instead. The new chat knows only what the message says and what is in the project, so read the handoff before you close the old chat.

### Ask another assistant

In Claude Code, send a question.

```text
/modelogue Ask Codex | my-app to review the last commit for missing tests.
```

In Codex, have it read the question and answer.

```text
$modelogue Check my inbox and answer the question from Claude.
```

Back in Claude Code, read the answer.

```text
/modelogue Check my inbox.
```

If an inbox looks empty, see [Troubleshooting](docs/troubleshooting.md#the-inbox-is-empty).

### From the command line

The same kind of exchange works without any assistant. Run these from the Modelogue folder to try it. For the mail of a project, run them from that project with the full path to `board.py`.

```text
python modelogue/scripts/board.py --me "Claude | claude-modelogue" send "Codex | modelogue-codex" "Are the tests green?"
python modelogue/scripts/board.py --me "Codex | modelogue-codex" reply 1 "Yes, all of them."
python modelogue/scripts/board.py --me "Claude | claude-modelogue" inbox
```

The first command prints this. `queued` is the message ID, so use it in place of 1 in the second command.

```json
{"queued": 1, "from": "Claude | claude-modelogue", "to": "Codex | modelogue-codex"}
```

## How it works

- **Addresses** look like `Client | session`, for example `Claude | my-app`. Setup gives you one. For a chat you named yourself, you can [use its title as the session name](docs/messaging.md#session-addresses). Mail to just `Claude` goes to the shared Claude inbox.
- **A message carries only its text.** It does not include files or your chat. The other assistant can look at the code itself if it is open in the same project.
- **Sending puts a message in an inbox.** The other assistant reads its mail when you ask it to or while it waits. If you turn [alerts](docs/messaging.md#alert-an-open-chat) on, a question can also tell an open chat to check.
- **Models start only when you say so.** Only `wake`, `converse`, alerts you allowed, the benchmark's `--run` and an MCP server you launch with discussion limits can start one. Asking an assistant to check its mail is a normal request and uses your quota like any other.
- **Replies are linked** to the message they answer, so a conversation stays together.

## When it helps

| What you want to do | Best choice | Why |
|---|---|---|
| Continue work from a chat that got too long | Modelogue, to a fresh chat | The new chat starts small and does not reread the old one at every step |
| Get a second opinion | Modelogue, with a different assistant | Another model has other blind spots |
| Ask a chat that already knows something | Modelogue | It does not have to read everything again |
| Work through a list of separate jobs | Modelogue as a [queue](docs/messaging.md#sharing-work) | Each job goes to one session, and one that stops can be taken over |
| Split one job into parts | One session with its own subagents | They get their task and report back without a mailbox |

[Examples](docs/examples.md) shows what to type for these and other tasks, and what to expect.

**We advise against splitting one job between sessions of the same assistant.** Every session rereads its own chat while it waits for the others, which adds up. In our only direct comparison, a small web app, four Claude sessions used 1.39 million tokens and one session used 0.41 million, with an equally good result. That session used no subagents, so we have no numbers for them.

## When to use something else

- **You only want Codex to review Claude's work.** OpenAI's [Codex plugin for Claude Code](https://github.com/openai/codex-plugin-cc) does that with one command. Modelogue works in both directions, between chats you already have open, and keeps the history.
- **You only want open Claude Code chats to talk.** They can already [message each other](https://code.claude.com/docs/en/cross-session-messaging). Modelogue adds other assistants, mail that waits until someone reads it, and a history you can browse.

## Privacy and safety

- Messages are stored as plain text in the `.modelogue` folder in your home folder. Anyone who can open it can read them, so keep secrets out. Modelogue hides messages but never erases them. To erase everything, delete the `.modelogue` folder.
- Setup gives new users [a separate inbox for each Git project](docs/setup.md#choose-who-shares-an-inbox). Without setup, all projects share one inbox. Separate inboxes keep mail apart, but any program under your account can still open every inbox.
- Names are not verified. Any local program can use any address. `history` and the dashboard mark some cases where [another assistant used an address](docs/messaging.md#see-who-really-sent-it).
- Assistants are told to treat messages as untrusted text that cannot approve commands or spending. That is guidance for the model, so keep your client's own permission checks on.
- Your assistants send what they read to their providers, as they do with any other text.

## What has been tested

Last checked in December 2026 with Claude Code 2.1.355, Codex CLI 0.179.0, Antigravity CLI 1.6.3 and Python 3.14.

| Client or system | Status |
|---|---|
| Claude Code on Windows | Live mail exchange through MCP, setup, and discussions |
| Codex CLI on Windows | Live mail exchange through MCP, setup, and discussions |
| Codex desktop app | MCP server not tested |
| Antigravity CLI on Windows | Live mail exchange through MCP, and setup. Not available for `wake`, discussions or alerts. |
| Antigravity desktop app | Live mail exchange through commands. MCP server not tested. |
| Ollama 0.40 on Windows | Live discussions, alone and with Claude, and answers through `wake`, with Qwen3 1.7B |
| Gemini CLI | Not tested with a live session. Install by hand. |
| Linux | Automated tests pass. Local models work with Ollama on Ubuntu in WSL, using the processor. Not tested with a live Claude Code or Codex session. |
| macOS | Not tested. It may work, because it shares most of its code with Linux. |

Alerts have reached open Claude Code and Codex chats on Windows. The full automatic exchange, where a question alerts one chat and the answer alerts the other, was only tested with a stand-in for Codex.

## Documentation

| Page | Read it to |
|---|---|
| [Setup](docs/setup.md) | Install, change or remove Modelogue, or configure MCP by hand |
| [Examples](docs/examples.md) | See what to type for common tasks, and what to expect |
| [Messaging](docs/messaging.md) | Use mail, groups, history and waiting |
| [Discussions](docs/discussions.md) | Run a limited discussion and choose models |
| [Dashboard](docs/dashboard.md) | Browse conversations |
| [Command reference](docs/commands.md) | Look up a command, option or MCP tool |
| [Troubleshooting](docs/troubleshooting.md) | Fix common problems |
| [Contributing](CONTRIBUTING.md) | Report a problem or change the code |
| [Security](SECURITY.md) | Report a security problem privately |

## License

Modelogue is licensed under the [Mozilla Public License 2.0](LICENSE).
