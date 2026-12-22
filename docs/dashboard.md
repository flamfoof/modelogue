# Dashboard

[Back to the overview](../README.md)

![Conversation list, transcript and token use in the dashboard, with example data](images/dashboard.png)

Send at least one message first. Run this from the Modelogue folder, then open the address it prints. Press Ctrl+C to stop.

```text
python modelogue/scripts/dashboard.py
```

The address is new each time, so old links stop working. **Do not share it.** Any program on your computer that has it can read your messages. The dashboard is read-only, works offline and makes no model calls.

- **Switch inboxes** with the list at the top, which appears when you have more than one. The dashboard opens the inbox for the current folder, or the latest one used.
- **Find a conversation** by searching for a client, session or ID. *Runs* shows [discussions](discussions.md) and *Running* shows those in progress.
- **Read it** three messages at a time. Use *Load earlier messages* for more.
- **Check your inboxes** with the *Inboxes* button, which shows activity and waiting mail for every address.
- **See token use** for each discussion, split into fresh input, cache reads, cache writes and output. Ordinary messages have no usage to show.

A discussion with no update for over three minutes is shown as interrupted.
