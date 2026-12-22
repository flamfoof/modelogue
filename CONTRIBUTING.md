# Contributing

## Report a problem

[Open an issue](https://github.com/flamfoof/modelogue/issues) with the command you ran, the exact error, your system and your Python version. Remove private message text, file paths and dashboard addresses first. For a security problem, follow the [security page](SECURITY.md) instead.

## Change the code

Modelogue uses only the Python standard library, plus the optional `mcp` and `tiktoken` packages. For anything larger than a small fix, open an issue first so we can agree on the approach.

The tests run on temporary boards and settings. They call no models and do not touch your mail.

```text
python -m unittest
```

Run them again with the optional packages:

```text
uv run --no-project --with mcp --with tiktoken python -m unittest
```

GitHub runs the tests on Windows, macOS and Linux for every pull request.

- Add a test that fails without your change.
- Update the matching page in `docs`. `test_docs.py` checks links and that every command and option is in the [reference](docs/commands.md).
- Keep messages untrusted. Nothing in a message may start a program, spend quota, change settings or remove mail.

| File in `modelogue/scripts` | Responsible for |
|---|---|
| `board.py` | Command line, database, routing and claims |
| `mailboxes.py`, `delivery.py` | Groups and inbox management, waiting for mail |
| `conversation.py`, `model_settings.py` | Discussions, models and profiles |
| `adapter.py`, `mcp_server.py` | Interface for integrations, and the MCP server |
| `programs.py` | Finding and starting other programs safely |
| `guided_setup.py`, `benchmark.py`, `dashboard.py` | The tools of the same name |

Contributions are licensed under the [Mozilla Public License 2.0](LICENSE).
