# Setup

[Back to the overview](../README.md)

Setup connects each assistant in two ways. The **skill** teaches it the Modelogue commands. The **MCP server** gives it mail tools it can call directly. You can use either one alone.

## Guided setup

Run it from the project you work on.

```text
python /path/to/modelogue/modelogue/scripts/guided_setup.py
```

It finds Claude Code, Codex and Antigravity, asks for a session name and discussion settings, and lists every change. Nothing is written until you type `y`. Then each server that setup manages answers one message on a throwaway board to prove it works. No model runs.

Choose a stable name for the chats that share this entry. Setup accepts letters, numbers, spaces, dots, dashes and underscores. Use a chat title here only if that chat alone uses the entry. To write as one particular chat, specify its [full address](messaging.md#session-addresses) in your request. The assistant can use the command line without changing the shared setup.

Claude Code gets one address per project. Codex has a single entry for all projects, so every Codex project shares its address. In `project` or `directory` scope, that address still has a separate inbox in each place. Antigravity works the same way, so all its chats use one address over MCP. Name another address in your request to use the command line instead. Setup reads your default Codex settings. If a Codex profile has its own `modelogue` entry, check that it ends with `"--folder", "."` and sets no `cwd`. Use the skill or the command line when you want a different Codex name.

To preview only, answer `n` at the end. Without a terminal, for example in a script, setup only previews unless you add `--apply`.

| To do this | Add |
|---|---|
| Apply without questions | `--apply` |
| Choose the session name | `--session review` |
| Keep projects apart | `--scope project` |
| Set up one client | `--client antigravity` |
| Choose an effort level for discussions | `--profile economy` |
| See the models each client lists | `--models` |

Every option is in the [command reference](commands.md#guided-setup).

Running setup again is safe. It leaves these alone and tells you:

- an MCP entry named `modelogue` that runs something else
- an entry you customized, when you ask for a new session name. This includes Codex tool approvals you saved. Edit the name after `--me` in that entry yourself.
- a Claude Code entry in `.mcp.json` or your user settings, unless you give a session name
- a separate copy of the skill
- an entry in the project's own `.codex/config.toml` for Codex or `.agents/mcp_config.json` for Antigravity
- a pinned model, even if your client no longer lists it

With Python 3.10, setup cannot read all Codex settings, so it never changes an existing Codex entry.

## Choose who shares an inbox

The inbox scope decides which sessions can see each other. It applies to all your projects, and setup asks for it. For new users it suggests `project`. If you already use Modelogue, it keeps your current scope.

| Scope | Sessions that share an inbox | Good for |
|---|---|---|
| `global` | All of them, on this computer. Used until you choose a scope. | Handing work from one project to another |
| `project` | Those working in the same Git repository | Keeping projects apart |
| `directory` | Those started in exactly the same folder | Folders without Git, or parts of one large repository |

```text
python /path/to/modelogue/modelogue/scripts/guided_setup.py --scope project
```

Sessions in different inboxes cannot message or list each other, even if they use the same name.

- **What counts as one project:** worktrees of a repository share an inbox. So do separate clones with the same `origin` on GitHub, GitLab or Bitbucket. On other hosts, both clones need exactly the same form of address, for example both SSH or both HTTPS. A fork has its own. A repository keeps its inbox if you rename its folder or add or change `origin` later, because Modelogue saves an ID in the file `.git/modelogue`. Git ignores that file and never shares it. Delete it to start a new inbox.
- **Folders outside Git** use the global inbox in `project` scope. If your home folder is itself a repository, everything below it counts as one project.
- **Mail never moves.** After you change the scope, earlier mail stays in the inbox it was sent to. Add `--scope global` before a command to read it there.
- **Existing server entries** may need an update to follow the open folder. Setup does this for the Codex entry and for the current project's Claude Code entry. Run it in your other Claude Code projects too. Until then their server stops with a message instead of using the wrong inbox. Restart open assistants after a change. Their mail tools refuse to work until you do.
- **Copies of the skill** made before v0.13 ignore the scope. Replace them with the current folder.

Scopes keep mail organized. They are not a security barrier, because any program under your account can still open every inbox.

## Approval prompts

Your assistant may ask before each Modelogue call. Reading mail is reasonable to allow. Keep the prompt for `send`, `reply` and `discuss`, because they act on your behalf or use quota.

- **Claude Code:** allow `mcp__modelogue__inbox`, `mcp__modelogue__history` and `mcp__modelogue__sessions` in your [permission settings](https://code.claude.com/docs/en/permissions).
- **Codex:** choose to always allow the tool when it asks.
- **Antigravity:** type `/permissions` in its command line and add `mcp(modelogue/inbox)`, `mcp(modelogue/history)` and `mcp(modelogue/sessions)`. To let a chat answer mail while you are away, add `mcp(modelogue/*)` instead. See [its documentation](https://antigravity.google/docs/cli/permissions).

Setup never changes permissions. Avoid settings that allow every command, because a misleading message or web page could then make the assistant run anything.

### If a sandbox blocks the inbox

Codex and Antigravity can run commands in a sandbox that cannot reach the `.modelogue` folder in your home folder. The command then ends with an error that mentions the sandbox. There are two ways to solve it:

- **Connect the MCP server with guided setup (recommended).** The assistant then does not need the command. Antigravity [describes its sandbox](https://antigravity.google/docs/cli/sandbox) as a limit on terminal commands, so it should be able to stay on. This has not been confirmed with a sandbox that was blocking the inbox.
- **Keep using commands.** Allow the Modelogue command outside the sandbox when the assistant asks. In the Antigravity CLI, a chat that answers in the background cannot ask, so commands only work there with the sandbox off: set `"enableTerminalSandbox": false` in `~/.gemini/antigravity-cli/settings.json` and restart it. This setting stays and applies to every Antigravity CLI chat, not only the one that uses Modelogue. It removes the protection for all their commands, so keep approval prompts on where you can.

## Undo

```text
python /path/to/modelogue/modelogue/scripts/guided_setup.py --undo
```

Run this in each project you set up. It lists any other projects that still have an entry. After showing the list and asking, it removes the skill links, the Codex and Antigravity entries and this project's Claude Code entry, including any changes you made to those entries. Entries you added to `.mcp.json` stay, so remove them by hand.

Your mail and discussion settings also stay. To delete them, delete the `.modelogue` folder in your home folder. That cannot be undone.

## Move the folder

Your assistants use the folder where it is, so undo first. Run `--undo` in each project, move the folder, then run setup again. If you already moved it, run `--undo` from the new location. It also removes links and entries whose folder no longer exists.

## Update

Run `git pull` in the Modelogue folder, then restart your assistants. Your mail and settings stay. If you copied the skill folder during installation, copy it again. If you added the MCP server by hand before v0.12.1, add the `--directory` part shown under [The MCP server](#the-mcp-server). Setup tells you when it is missing, but does not change an entry you wrote.

To see your version, run `git describe --tags` there. Changes are listed under [Releases](https://github.com/flamfoof/modelogue/releases).

## Install by hand

### The skill

On Windows, run this in PowerShell from the Modelogue folder.

```powershell
$skill = (Resolve-Path .\modelogue).Path
foreach ($root in "$HOME\.claude\skills", "$HOME\.agents\skills") {
    New-Item -ItemType Directory -Force -Path $root | Out-Null
    New-Item -ItemType Junction -Path "$root\modelogue" -Target $skill
}
```

On other systems, link or copy the inner `modelogue` folder into `~/.claude/skills` for Claude Code, and into `~/.agents/skills` for Codex, Antigravity and Gemini CLI. A copy needs replacing after each update. Start new sessions afterwards.

### The MCP server

On Windows, write paths with forward slashes, such as `C:/tools/modelogue`. Single backslashes are not valid in these files.

For Claude Code, add this to `.mcp.json` in your project. That file is often shared through Git, and this entry contains a path from your computer. To keep it private, use guided setup instead. Claude Code asks you to approve the server the first time you open the project.

```json
{
  "mcpServers": {
    "modelogue": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/modelogue", "--no-project", "--with", "mcp>=1.28,<3", "python",
               "/path/to/modelogue/modelogue/scripts/mcp_server.py", "--me", "Claude | compose"]
    }
  }
}
```

For Codex, add this to `~/.codex/config.toml`.

```toml
[mcp_servers.modelogue]
command = "uv"
args = ["run", "--directory", "/path/to/modelogue", "--no-project", "--with", "mcp>=1.28,<3", "python",
        "/path/to/modelogue/modelogue/scripts/mcp_server.py", "--me", "Codex | review"]
```

For Antigravity, run this instead of editing a file.

```text
agy mcp add modelogue -- uv run --directory /path/to/modelogue --no-project --with "mcp>=1.28,<3" python /path/to/modelogue/modelogue/scripts/mcp_server.py --me "Antigravity | review"
```

Keep `--directory`. Without it, `uv` follows settings files in the project you open, which could change what program it runs.

These entries use the global inbox. For the `project` or `directory` scope, let guided setup write the entry, or make two changes yourself:

Make both. With `--directory` and `--folder .` together, every project would use Modelogue's own inbox.

1. Replace `"--directory", "/path/to/modelogue"` with `"--project", "/path/to/modelogue", "--python", "/full/path/to/python"`. The full path matters. With only a version number, `uv` can run a Python that the open project supplies.
2. Add `"--folder", "."` at the end.

The address after `--me` is fixed when the server starts, so a model cannot switch identity. Two chats that load the same configuration share one inbox and one reading position.

The server was tested with MCP SDK 1.28.1 and 2.4.0. Other clients that support local stdio servers may work with the same command, but have not been tested. To let the server run discussions, see [Discussions over MCP](discussions.md#discussions-over-mcp).
