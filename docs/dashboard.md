# Dashboard

[Back to the overview](../README.md)

![Conversation list, transcript and token use in the dashboard, with example data](images/dashboard.png)

Send at least one message first. Then run this from your project, using the path to your download, to open the dashboard in your browser.

```text
python /path/to/modelogue/modelogue/scripts/dashboard.py --open
```

It stops an hour after you close its last page, when you press Ctrl+C, or when you run the same command with `--stop`. To start it with a click from now on, run the same command with `--shortcut` instead. That adds *Modelogue* to your Windows desktop or Linux application menu, for the inbox of the folder you run it in. Delete the shortcut to undo it. Without an option, the command only prints the address. There is one dashboard at a time, so running it again shows the address of the first.

After an update, the command replaces the dashboard that is still running, and its old page tells you so. The same happens when you open it from two different copies of Modelogue. A dashboard from before v0.14.23 cannot be replaced, so stop that one yourself.

The address is new each time, so old links stop working. **Do not share it.** Any program on your computer that has it can read your messages. The dashboard cannot send, change or delete mail. It works offline and makes no model calls.

- **Switch inboxes** with the list at the top, which appears when you have more than one. The dashboard opens the inbox for the current folder, or the latest one used. The inbox with the newest mail comes first, and each shows when it was last updated and how many conversations you have not read.
- **See what is new.** The conversation with the newest message comes first, with its date and the start of its latest message. A closed envelope marks one with messages you have not opened yet. *Unread* shows only those, and *Read all* clears them. The browser tab shows how many are unread in all inboxes, even while you use another tab.
- **Group the list** by day, by session names or not at all, with the small menu above it.
- **Pin or mute.** Pinned conversations stay on top. Muted ones stay in the list, but do not count as unread. This only affects the dashboard, and assistants still get their mail.
- **Choose what the bell does** for each inbox: count unread conversations, also show desktop notifications, or mute the inbox. Notifications are off until you choose them and your browser asks you to allow them. They name the inbox but never show message text. The dashboard has to stay open in a tab, and new mail can take a minute to appear.
- **See what is stuck** with *Waiting*. *No answer yet* lists questions, the oldest first, and names who they are waiting for. *Reply not acknowledged* follows below, and is often just the end of a conversation. A message stops waiting when it is answered or acknowledged, or when its recipient later sends the other side a new message. Mute a conversation to leave it out. This does not depend on what you have read.
- **Find a conversation** by searching for words in its messages, or for a client, session or ID. Opening a result shows the newest message that matches. *Runs* shows [discussions](discussions.md) and *Running* shows those in progress.
- **Read it** from the first message you have not read, marked *New*. A conversation you have read opens at its last three messages. Use *Load earlier messages* for more.
- **Formatting.** Lists, code, tables and web links are shown as such. *Source* shows exactly what was sent, and *Copy* copies it. Messages can never add their own HTML to the page, and a named link always shows the site it leads to.
- **Hand it to an assistant** with *Copy reference*. Paste the line into the chat of an assistant that took part, and add what it should do. It contains the conversation number and the command to read it, but no message text. For an assistant that did not take part, use *Export*.
- **Export** the whole conversation as a Markdown file, to keep or share. Check it for private details before you share it.
- **Use the keyboard.** `j` and `k` move through the conversations, `/` searches, `u` shows only unread, `p` pins and `m` mutes. `?` lists them all.
- **Check your inboxes** with the *Inboxes* button, which shows activity and waiting mail for every address.
- **See who has read a message.** *Seen by* below an unanswered message names the assistants it was [shown to](messaging.md#see-whether-it-was-read).
- **See token use** for each discussion and for answers from [`wake --keep`](messaging.md#keep-one-chat-between-messages), split into fresh input, cache reads, cache writes and output. Modelogue cannot know what other messages cost.
- **Change the colors.** The dashboard is dark unless you choose light with the round button at the top. The list beside it offers your [Oh My Posh themes](#oh-my-posh-themes).

Your colors, grouping, pins, mutes and what you have read are kept in `.modelogue/dashboard.json` in your home folder. They do not affect the assistants: a message you have read here still waits in their inboxes. Everything counts as unread the first time.

A discussion with no update for over three minutes is shown as interrupted.

## Oh My Posh themes

If you use [Oh My Posh](https://ohmyposh.dev), the dashboard can take its colors from any of your prompt themes. It lists the themes in the folder named by `POSH_THEMES_PATH`, the file named by `POSH_THEME`, and any you put in `.modelogue/themes` in your home folder. Without a theme file, the list is hidden.

A prompt theme does not describe a whole page, so its colors and icons are matched by meaning.

| Dashboard | Theme color |
|---|---|
| Links, selection, unread marks | The `path` segment |
| Background | A tint of the most used dark color |
| Agreed, error and limit labels | The closest green, red and yellow |
| Claude, Codex and the token chart | The closest orange, teal, yellow and purple |
| Icons for the inbox, dates and participants | The `path`, `time`, and `session` or `os` icons |
| Icons for running and failed discussions | The `executiontime` and `status` icons |
| Pointed status labels | A `path` segment that ends in a Powerline arrow |

Icons need a [Nerd Font](https://www.nerdfonts.com) installed on the computer. Without one they are left out, instead of showing empty boxes. With one, icons inside messages are shown too.

Where a theme has nothing close, the usual color stays. Colors are made lighter or darker when text would be hard to read, so they can differ slightly from your prompt. Every theme works in dark and light mode. JSON files work as they are. TOML files need Python 3.11 or later, and YAML files need `python -m pip install pyyaml`. The files are only read, and Oh My Posh itself is never started.
