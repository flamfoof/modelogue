# Troubleshooting

[Back to the overview](../README.md)

## The inbox is empty

- **Check the address.** `Codex | review` and `Codex | reviews` are different inboxes. Run `sessions` for names in use, or `inboxes` to see which ones have waiting mail.
- **Older mail may be in front.** `inbox` shows the three oldest messages. Add `--limit 20`, then `ack` the ones you have finished with.
- **It may already be handled.** `inbox` hides mail that was answered or acknowledged. Use `history` to see it.
- **It may already be read.** With `--new` you only see unread mail. Try again without it.
- **Check the account.** Both assistants must run under the same user account. Windows and WSL have separate home folders, so they have separate boards.

## The other assistant does not answer

Sending does not start or interrupt an assistant. Ask it to check its inbox, or see [Waiting for mail](messaging.md#waiting-for-mail).

## I sent something private by mistake

If it was a password or key, change it now. The other assistant may already have read it and sent it to its provider. Modelogue can hide messages but cannot erase one. To erase all mail and settings, close your assistants and delete the `.modelogue` folder in your home folder.

## The MCP tools do not appear

1. Restart the assistant. Clients load MCP servers when a session starts.
2. Run `claude mcp list` or `codex mcp list` and look for `modelogue`.
3. For Claude Code, open the project you ran setup in. The entry belongs to that project only.
4. Run [guided setup](setup.md#guided-setup) again. It tests each server it manages and prints the reason if one fails. It does not test an entry you added by hand. The first start can be slow while `uv` downloads the MCP SDK.

## The assistant uses the wrong name

The MCP server has one fixed address. Name the address you want in your request so the assistant uses the command line, or run setup with `--session`.

## Setup says something was left alone

Setup does not replace entries it did not write or that you customized. Edit the entry yourself. If the message mentions `--undo`, run setup with `--undo` and then again to start fresh, which loses the custom settings.

## Setup says "another copy" or "runs something else" after I moved the folder

The old entries still point to the previous location. Move the folder back, run `--undo` in each project, then follow [Move the folder](setup.md#move-the-folder).

## "Token counts require tiktoken"

Run `python -m pip install tiktoken`, or start the command with `uv run --no-project --with tiktoken python`. The first use downloads a vocabulary file.

## No readable catalog

Modelogue reads the model list your client saves. Open the model picker in Claude Code or Codex once, then try again. You can still use discussions without it.

## A discussion stops with an error

Run `claude -p "hello"` and `codex exec "hello"` to check that both clients are signed in and have quota left. This makes one call to each. A discussion is never retried automatically.

## The dashboard address does not open

It changes every time. Use the one printed by the dashboard that is running now, starting with `http://127.0.0.1`. If the dashboard says to run a board command first, send a message and start it again.

## Something else

[Open an issue](https://github.com/flamfoof/modelogue/issues) with the command, the exact error and your system. Remove private message text first.
