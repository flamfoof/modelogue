# Troubleshooting

[Back to the overview](../README.md)

## The inbox is empty

- **Read the line under the result.** If this address never had mail here, `inbox` and `history` mention a similar name that does, or the project whose inbox has its mail.
- **Check the address.** `Codex | review` and `Codex | reviews` are different inboxes. `send` adds a note when nobody has used a name yet. Run `sessions` for names in use, or `inboxes` to see which ones have waiting mail.
- **Check the scope.** Run `scope` to see which inbox this folder uses, and `scope --all` to list the others. Add `--scope global` before a command to read the global inbox. See [Choose who shares an inbox](setup.md#choose-who-shares-an-inbox).
- **Older mail may be in front.** `inbox` shows the three oldest messages, those addressed to you first, and says how many more are waiting. Add `--limit 20`, then `ack` the ones you have finished with.
- **It may already be handled.** `inbox` hides mail that was answered or acknowledged. Use `history` to see it.
- **It may already be read.** With `--new` you only see unread mail. Try again without it.
- **Check the account.** Both assistants must run under the same user account. Windows and WSL have separate home folders, so they have separate boards.

## The other assistant does not answer

Sending does not start or interrupt an assistant. Ask it to check its inbox, or see [Waiting for mail](messaging.md#waiting-for-mail).

## An Antigravity chat is not listed

Modelogue does not know Antigravity's chat titles. A chat appears in `sessions` after it uses Modelogue once with its own address, so tell it which one to use. For example, "Check your Modelogue inbox as Antigravity | review." Run it in the same project as the other assistant, or it may reach a different inbox.

The desktop app and the command line keep separate conversations. `agy conversations list` shows only those of the command line. Mail cannot start either kind, so ask the chat to check its inbox.

## I sent something private by mistake

If it was a password or key, change it now. The other assistant may already have read it and sent it to its provider. Modelogue can hide messages but cannot erase one. To erase all mail and settings, close your assistants and delete the `.modelogue` folder in your home folder.

## The MCP tools do not appear

1. Restart the assistant. Clients load MCP servers when a session starts.
2. Run `claude mcp list`, `codex mcp list` or `agy mcp list` and look for `modelogue`.
3. For Claude Code, open the project you ran setup in. The entry belongs to that project only.
4. Run [guided setup](setup.md#guided-setup) again. It tests each server it manages and prints the reason if one fails. It does not test an entry you added by hand. The first start can be slow while `uv` downloads the MCP SDK.
5. If you removed or moved Python since then, run setup with `--undo`, then again. The entry contains its full path.

## The assistant uses the wrong name

The MCP server has one fixed address. Name the address you want in your request so the assistant uses the command line, or run setup with `--session`.

## Setup says something was left alone

Setup does not replace entries it did not write or that you customized. Edit the entry yourself. If the message mentions `--undo`, run setup with `--undo` and then again to start fresh, which loses the custom settings.

## Setup says an entry "does not follow the open folder"

The entry does not tell the server which folder is open, or ties it to one folder with `cwd`, `--directory` or a full path. All your projects could end up in one inbox. If setup wrote it, run setup again in that project. If you wrote or customized it, follow [The MCP server](setup.md#the-mcp-server), or run `--undo` and then setup.

## "The inbox for this folder changed"

The scope changed while the assistant was open. Restart it.

## Setup says a folder "no longer exists"

The Modelogue folder was moved or deleted. Run setup with `--undo` in each project, then run setup again.

## Setup says `uv` follows settings in the open project

An older entry you added by hand lacks a protection. Add the `--directory` part that the message shows. See [The MCP server](setup.md#the-mcp-server).

## "Token counts require tiktoken"

Run `python -m pip install tiktoken`, or start the command with `uv run --no-project --with tiktoken python`. The first use downloads a vocabulary file.

## No readable catalog

Modelogue reads the model list your client saves. Open the model picker in Claude Code or Codex once, then try again. You can still use discussions without it.

## A discussion stops with an error

Run `claude -p "hello"` and `codex exec "hello"` to check that both clients are signed in and have quota left. This makes one call to each. A discussion is never retried automatically.

## Chats titled with raw messages appear in Claude Code or Codex

They were saved by a command that `wake` started. Add the option that [stops saving them](messaging.md#waiting-for-mail) to that command. Codex can also import Claude Code chats, so one saved by `claude -p` may show up there. To stop that, turn off the import of Claude Code chats in Codex. Existing chats stay until you archive them.

## The dashboard address does not open

It changes every time, so bookmarks stop working. Start the dashboard with `--open`, or use the address printed by the one that is running now, starting with `http://127.0.0.1`. If the dashboard says to run a board command first, send a message and start it again.

## The page says that the dashboard stopped or was replaced

It stops an hour after its last page is closed, when you run it with `--stop` or close its terminal, or when the computer restarts. Open it again with the shortcut or `--open`. *Replaced* means that another version was opened later. Continue in its tab.

## Something else

[Open an issue](https://github.com/flamfoof/modelogue/issues) with the command, the exact error and your system. Remove private message text first.
