# Contributing

## Report a problem

[Open an issue](https://github.com/flamfoof/modelogue/issues) with the command you ran, the exact error, your system and your Python version. Remove private message text, file paths and dashboard addresses first.

## Change the code

Modelogue uses only the Python standard library, plus the optional `mcp` and `tiktoken` packages. For anything larger than a small fix, open an issue first so we can agree on the approach.

The tests run on temporary boards and settings. They call no models and do not touch your mail.

```text
python test_board.py
python test_groups.py
python test_conversation.py
python test_profiles.py
python test_adapter.py
python test_mcp.py
python test_setup.py
python test_dashboard.py
python test_docs.py
```

Run them again with the optional packages:

```text
uv run --no-project --with mcp --with tiktoken python test_mcp.py
```

- Add a test that fails without your change.
- Update the matching page in `docs`. `test_docs.py` checks links and that every command and option is in the [reference](docs/commands.md).
- Keep messages untrusted. Nothing in a message may start a program, spend quota, change settings or remove mail.

| File in `modelogue/scripts` | Responsible for |
|---|---|
| `board.py` | Command line, database, routing and claims |
| `mailboxes.py`, `delivery.py` | Groups and inbox management, waiting for mail |
| `conversation.py`, `model_settings.py` | Discussions, models and profiles |
| `adapter.py`, `mcp_server.py` | Interface for integrations, and the MCP server |
| `guided_setup.py`, `benchmark.py`, `dashboard.py` | The tools of the same name |

Contributions are licensed under the [Mozilla Public License 2.0](LICENSE).
