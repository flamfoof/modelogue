# SPDX-License-Identifier: MPL-2.0
"""Connect installed clients to Modelogue. Previews every change unless you confirm it.

Clients are registered through their own commands, so their configuration files are never edited here.
"""
import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import model_settings
import scopes
from adapter import Adapter
from programs import check_arguments, command_line, find, protected


SKILL = Path(__file__).resolve().parent.parent
SERVER = SKILL / "scripts/mcp_server.py"
OTHERS = ("ollama", "hermes", "opencode", "gemini", "pi", "grok")


def launcher():
    uv = find("uv")
    if uv:
        # Avoid < and > here. Clients installed as .cmd shims would treat them as redirection.
        # The server must start in the open folder to find its inbox, but uv would also take settings and
        # a virtual environment from there. --project moves the settings, and only a full Python path
        # stops uv from running the project's own .venv.
        # The newest SDK does not support every Python version that Modelogue does, so leave the choice to uv.
        python = getattr(sys, "_base_executable", None) or sys.executable
        return [uv, "run", "--project", str(SKILL), "--python", python, "--no-project", "--with", "mcp~=2.0",
                "python", str(SERVER)]
    if importlib.util.find_spec("mcp"):
        return [sys.executable, str(SERVER)]
    raise ValueError("Install uv, or run python -m pip install mcp, then retry.")


def server_command(address):
    return [*launcher(), "--me", address, "--folder", "."]


def former_command(address):
    """The entry that setup wrote before inboxes could be separated."""
    command = launcher()
    if "--project" in command:
        start = command.index("--project")
        command[start:start + 4] = ["--directory", str(SKILL)]
    return [*command, "--me", address]


def run(client, *args, project, check=True):
    result = subprocess.run(command_line([find(client), *args]), cwd=project, env=protected(), stdin=subprocess.DEVNULL,
                            capture_output=True, encoding="utf-8", errors="replace", timeout=60)
    if check and result.returncode:
        raise ValueError(f"{client} {' '.join(args[:2])} failed: {(result.stderr or result.stdout).strip()}")
    return result


class Claude:
    label = "Claude"
    program = "claude"
    scope = "this project only"

    @staticmethod
    def skill():
        return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "skills/modelogue"

    @staticmethod
    def read(path):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return {}
        except ValueError as error:
            raise ValueError(f"Cannot read {path}: {error}") from error
        if not isinstance(data, dict):
            raise ValueError(f"Cannot read {path}: expected a JSON object")
        return data

    @staticmethod
    def settings():
        return Claude.read(Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home()) / ".claude.json")

    @staticmethod
    def registered(project):
        # claude mcp get starts the server to report its health. Reading the file does not.
        for name, options in Claude.settings().get("projects", {}).items():
            # One folder can appear twice with different separators.
            if Path(name) == project and (options.get("mcpServers") or {}).get("modelogue"):
                return options["mcpServers"]["modelogue"]
        return None

    @staticmethod
    def elsewhere(project):
        """Find an entry in a wider scope, which a project entry would override."""
        for place, data in ((".mcp.json", Claude.read(project / ".mcp.json")), ("user settings", Claude.settings())):
            entry = (data.get("mcpServers") or {}).get("modelogue")
            if entry:
                return entry, place
        return None

    @staticmethod
    def others(project):
        """Map other projects to their entry, if setup would remove it."""
        return {name: entry for name, options in Claude.settings().get("projects", {}).items() if Path(name) != project
                and (entry := (options.get("mcpServers") or {}).get("modelogue")) and (address_of(entry) or moved(entry))}

    @staticmethod
    def add(project, command):
        run("claude", "mcp", "add", "-s", "local", "modelogue", "--", *command, project=project)

    @staticmethod
    def remove(project):
        run("claude", "mcp", "remove", "-s", "local", "modelogue", project=project)


class Codex:
    label = "Codex"
    program = "codex"
    scope = "every Codex project"

    @staticmethod
    def skill():
        return Path.home() / ".agents/skills/modelogue"

    @staticmethod
    def registered(project):
        if Codex.elsewhere(project):
            return None  # Codex merges this file into what it reports, but its commands cannot change it.
        return Codex.reported(project)

    @staticmethod
    def overridden(project):
        """True if Codex reports another entry than its own file holds, which its commands would change instead."""
        own = Codex.read(Codex.folder() / "config.toml") or {}
        entry = ("command" in own or "url" in own) and Codex.reported(project)
        return bool(entry) and any((own.get(key) or None) != (entry.get(key) or None)
                                   for key in ("command", "url", "args", "cwd"))

    @staticmethod
    def reported(project):
        result = run("codex", "mcp", "get", "modelogue", "--json", project=project, check=False)
        if result.returncode:
            if "No MCP server named" in result.stderr:
                return None
            # codex mcp add overwrites silently, so an unreadable entry must stop here.
            raise ValueError(f"Cannot read Codex MCP settings: {result.stderr.strip()}")
        entry = json.loads(result.stdout)
        settings = {key: value for key, value in entry.items() if key not in ("name", "enabled", "transport")}
        return Codex.saved() | settings | entry["transport"] | {"disabled": entry.get("enabled") is False}

    @staticmethod
    def saved():
        """Read the entry from its file, because codex mcp get leaves out settings such as tool approvals."""
        entry = Codex.read(Codex.folder() / "config.toml")
        if entry is None:
            return {"settings Python 3.10 cannot read": True}
        return {key: value for key, value in entry.items() if key != "enabled"}

    @staticmethod
    def folder():
        return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")

    @staticmethod
    def read(path):
        """Return the entry in one file, or None if this Python cannot read TOML."""
        try:
            import tomllib
        except ImportError:
            return None
        try:
            with path.open("rb") as file:
                return tomllib.load(file).get("mcp_servers", {}).get("modelogue", {})
        except FileNotFoundError:
            return {}
        except ValueError as error:
            raise ValueError(f"Cannot read {path}: {error}") from error

    @staticmethod
    def elsewhere(project):
        """Find an entry in the project's own file, which takes priority over the global one."""
        path = project / ".codex/config.toml"
        entry = path.parent.resolve() != Codex.folder().resolve() and Codex.read(path)
        return (entry, ".codex/config.toml") if entry else None

    @staticmethod
    def others(project):
        return {}

    @staticmethod
    def add(project, command):
        run("codex", "mcp", "add", "modelogue", "--", *command, project=project)

    @staticmethod
    def remove(project):
        run("codex", "mcp", "remove", "modelogue", project=project)


class Antigravity:
    label = "Antigravity"
    program = "agy"
    scope = "every Antigravity project"

    @staticmethod
    def skill():
        return Codex.skill()

    @staticmethod
    def read(path):
        # A new installation has an empty file.
        empty = path.exists() and not path.read_text(encoding="utf-8-sig").strip()
        return (({} if empty else Claude.read(path)).get("mcpServers") or {}).get("modelogue")

    @staticmethod
    def registered(project):
        return Antigravity.read(Path.home() / ".gemini/config/mcp_config.json")

    @staticmethod
    def elsewhere(project):
        entry = Antigravity.read(project / ".agents/mcp_config.json")
        return (entry, ".agents/mcp_config.json") if entry else None

    @staticmethod
    def others(project):
        return {}

    @staticmethod
    def add(project, command):
        run("agy", "mcp", "add", "modelogue", "--", *command, project=project)

    @staticmethod
    def remove(project):
        run("agy", "mcp", "remove", "modelogue", project=project)


CLIENTS = {"claude": Claude, "codex": Codex, "antigravity": Antigravity}
DISCUSSIONS = ("claude", "codex")


def address_of(entry):
    """Return the address of an entry that runs this checkout's server, otherwise None."""
    args = entry.get("args") or []
    if any(Path(arg).name == SERVER.name and Path(arg).resolve() == SERVER for arg in args) and "--me" in args[:-1]:
        return args[args.index("--me") + 1]
    return None


def moved(entry):
    """True for an entry whose Modelogue folder no longer exists."""
    ending = SERVER.parts[-3:]
    return any(Path(arg).parts[-3:] == ending and not Path(arg).exists() for arg in entry.get("args") or [])


def follows_project(entry):
    """True if uv would read settings from the open project, which could change what it runs."""
    args = entry["args"]
    if Path(entry.get("command") or "").stem.lower() != "uv" or "--directory" in args:
        return False
    return not ("--project" in args and "--python" in args[:-1] and os.path.isabs(args[args.index("--python") + 1]))


def extras(entry):
    # An empty tool list means that no tool is allowed, so it counts as a setting.
    return sorted(key for key, value in entry.items() if key not in ("type", "command", "args")
                  and (value or key == "enabled_tools" and value is not None))


def customized(entry):
    """True unless setup would write exactly this entry, so nothing is lost by replacing it."""
    def plain(command):
        # Running setup with another Python changes only this path.
        start = command.index("--python") + 1 if "--python" in command else len(command)
        return command[:start] + command[start + 1:]

    address = address_of(entry)
    return extras(entry) or plain([entry.get("command"), *entry["args"]]) not in (
        plain(server_command(address)), plain(former_command(address)))


def option(args, name):
    """Return the value of a command-line option written either way, or None."""
    for index, part in enumerate(args):
        if part.startswith(name + "="):
            return part.partition("=")[2]
        if part == name and index + 1 < len(args):
            return args[index + 1]
    return None


def blocked(entry, scope, project=None):
    """True if the server would not follow the open folder, so it would refuse to start or use a wrong inbox.

    Give the project for an entry that only serves that project. It may then name its folder.
    """
    if scope == "global":
        return False
    args = entry.get("args") or []
    folder = option(args, "--folder")
    if folder and os.path.isabs(folder):
        return not project or Path(folder).resolve() != project
    # Both settings move the server, so a relative folder no longer means the open one.
    return not folder or os.path.normpath(folder) != "." or bool(entry.get("cwd")) or option(args, "--directory") is not None


def is_link(path):
    try:
        return bool(os.readlink(path))
    except OSError:
        return False


def link(path):
    if path.exists():
        return  # Clients can share one skills folder.
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(SKILL), str(path))  # Symlinks need extra rights on Windows.
    else:
        path.symlink_to(SKILL, target_is_directory=True)


def unlink(path):
    if not os.path.lexists(path):
        return
    os.rmdir(path) if os.name == "nt" else path.unlink()


def plan_skill(client, undo, scope):
    path = client.skill()
    if not os.path.lexists(path):
        return "ok" if undo else "change", f"skill link {path}", lambda: link(path)
    if is_link(path) and not path.exists():
        if undo:
            return "change", f"skill link {path}, whose folder no longer exists", lambda: unlink(path)
        return "skip", f"skill link {path} points to a folder that no longer exists. Run --undo, then setup again", None
    if not (path.exists() and path.resolve() == SKILL):
        old = scope != "global" and not (path / "scripts/scopes.py").exists()
        return "skip", (f"skill at {path} is another copy, left alone"
                        + (f". It ignores the {scope} scope until you replace it" if old else "")), None
    if undo and not is_link(path):
        return "skip", f"skill at {path} is this checkout, left alone", None
    return "change" if undo else "ok", f"skill link {path}", lambda: unlink(path)


def in_use(client, project):
    """True if this client may still run this checkout, also when its command is not on PATH."""
    try:
        wider = client.elsewhere(project)
        if client is Codex and not find("codex"):
            entry = Codex.saved() if (Codex.folder() / "config.toml").exists() else None
        else:
            entry = client.registered(project)
        found = [item for item in (entry, wider and wider[0]) if item]
        return any(address_of(item) or not (item.get("command") or item.get("url")) for item in found)
    except (ValueError, OSError):
        return True  # Unreadable settings. Leaving a link behind does less harm than breaking a client.


def user_of(skill, project, leaving=()):
    """Return a client that still needs a skills folder which several clients share."""
    sharing = {name: client for name, client in CLIENTS.items() if client.skill() == skill}
    return len(sharing) > 1 and next((client for name, client in sharing.items()
                                      if name not in leaving and in_use(client, project)), None)


def plan_unlink(client, project, scope, leaving):
    path = client.skill()

    def kept(user):
        return f"skill link {path} is still used by {user.label}, left alone"

    def remove():
        user = user_of(path, project)  # Look again, because setup waited for an answer.
        if user:
            return kept(user)
        unlink(path)

    state, text, _ = plan_skill(client, True, scope)
    user = state == "change" and user_of(path, project, leaving)
    return ("skip", kept(user), None) if user else (state, text, remove)


def plan_server(client, project, address, explicit, undo, scope):
    def unchanged(action):
        """Setup may have waited for an answer, and some clients overwrite an entry without a warning."""
        def act():
            if client.registered(project) != entry or client.elsewhere(project) != wider:
                raise ValueError(f"The {client.label} MCP settings changed in the meantime. Nothing was replaced. "
                                 "Run setup again")
            action()
        return act

    def confirm(action, expected):
        action()
        entry = client.registered(project)
        if (entry and address_of(entry)) != expected:
            raise ValueError(f"The {client.label} MCP change did not take effect")

    if client is Codex and not client.elsewhere(project) and client.overridden(project):
        return "skip", "MCP entry named modelogue is overridden by another settings file, left alone", None
    entry, wider = client.registered(project), client.elsewhere(project)
    if entry is None:
        if undo:
            if wider and client is not Claude:
                return "skip", f"MCP entry in {wider[1]}, left alone. Remove it by hand", None
            return "ok", "MCP server not registered", None
        text = f"MCP server as {address} for {client.scope}"
        if wider:
            current = address_of(wider[0]) or "another server"
            if not explicit or client is not Claude:
                return "skip", (f"MCP entry in {wider[1]} already runs {current}, left alone" + (
                    f". It does not follow the open folder, so it cannot be used in {scope} scope" if address_of(wider[0]) and blocked(wider[0], scope, project if client is Claude else None) else "")), None
            text += f". This overrides {current} in {wider[1]}"
        command = server_command(address)
        check_arguments(find(client.program), command)
        return "change", text, unchanged(lambda: confirm(lambda: client.add(project, command), address))
    current = address_of(entry)
    if current is None and moved(entry):
        text = "MCP server entry for a Modelogue folder that no longer exists"
        if undo:
            return "change", text, unchanged(lambda: confirm(lambda: client.remove(project), None))
        return "skip", f"{text}. Run --undo, then setup again", None
    if current is None:
        return "skip", "existing MCP entry named modelogue runs something else, left alone", None
    if undo:
        extra = f", including its {', '.join(extras(entry))}" if extras(entry) else ""
        return "change", f"MCP server as {current} for {client.scope}{extra}", unchanged(
            lambda: confirm(lambda: client.remove(project), None))
    if follows_project(entry):
        return "skip", (f"MCP entry for {current} lets uv follow settings in the open project, which could change what "
                        f'it runs. Add "--directory", "{SKILL.as_posix()}" after "run" in its arguments'), None
    outdated = blocked(entry, scope, project if client is Claude else None)
    if outdated and customized(entry):
        return "skip", (f"MCP entry for {current} has custom settings and cannot tell which folder is open. Run --undo first "
                        "to replace it, or see docs/setup.md to add --folder yourself"), None
    if not explicit:
        address = current
    if current.lower() == address.lower() and not outdated:
        return "ok", f"MCP server as {current} for {client.scope}", None
    if customized(entry):
        return "skip", (f"MCP entry for {current} has custom settings, left alone. Edit its --me yourself, "
                        "or run --undo first to replace it"), None
    command = server_command(address)
    check_arguments(find(client.program), command)

    def replace():
        client.remove(project)
        try:
            confirm(lambda: client.add(project, command), address)
        except BaseException:  # Ctrl+C here would otherwise leave no entry.
            client.add(project, [entry["command"], *entry["args"]])
            raise

    if current.lower() == address.lower():
        return "change", f"MCP server as {current}, updated to follow the open folder, for {client.scope}", unchanged(replace)
    return "change", f"MCP server address from {current} to {address} for {client.scope}", unchanged(replace)


def describe_models(name, path, listing, address):
    """Report settings and stale pins. Never start a client to refresh the list."""
    settings = model_settings.resolve(model_settings.load(path), address)
    effort = settings["effort"] or "client default"
    lines = [f"model {settings['model'] or 'client default'}, {model_settings.profile_of(settings)} profile, effort {effort}"]
    try:
        available = model_settings.catalog(name)
    except ValueError as error:
        return lines + ([str(error)] if listing else [])
    if settings["model"] and settings["model"] not in available["models"]:
        lines.append(f"{settings['model']} is not in the client's cached list. It may be an alias or "
                     "unavailable. Setting kept.")
    if listing:
        lines.append(f"cached list from {available['fetched_at']}")
        for model, levels in available["models"].items():
            hint = available["provider_suggested_effort"].get(model)
            lines.append(f"  {model} ({', '.join(levels) or 'no effort levels listed'}"
                         + (f", provider suggests {hint})" if hint else ")"))
    return lines


def check_server(command, address):
    """Launch the registered server on a disposable board and complete one handoff. No model runs."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        peer = Adapter("Setup | check", folder=Path(folder))
        sent = peer.send(address, "ping")["queued"]
        process = subprocess.Popen([*command, "--board", folder], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, encoding="utf-8")
        errors = []
        drain = threading.Thread(target=lambda: errors.extend(process.stderr), daemon=True)
        drain.start()
        # The first launch can download the MCP SDK.
        timer = threading.Timer(180, process.kill)
        timer.start()

        def request(method, **params):
            request.count += 1
            process.stdin.write(json.dumps(dict(jsonrpc="2.0", id=request.count, method=method, params=params)) + "\n")
            process.stdin.flush()
            line = process.stdout.readline()
            if not line:
                process.wait(timeout=10)
                drain.join(timeout=5)
                raise ValueError(f"The server stopped: {''.join(errors).strip()[-500:]}")
            reply = json.loads(line)
            if "error" in reply or reply["result"].get("isError"):
                raise ValueError(f"The server refused {method}: {line.strip()[:500]}")
            return reply["result"]

        request.count = 0
        try:
            request("initialize", protocolVersion="2025-06-18", capabilities={},
                    clientInfo=dict(name="modelogue-setup", version="0"))
            process.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
            request("tools/call", name="reply", arguments=dict(id=sent, body="pong"))
        finally:
            timer.cancel()
            process.kill()
            process.wait()
            for stream in (process.stdin, process.stdout, process.stderr):
                try:
                    stream.close()
                except OSError:
                    pass
        answers = [(row["sender"], row["body"], row["reply_to"]) for row in peer.inbox()["messages"]]
        if answers != [(address, "pong", sent)]:
            raise ValueError(f"Expected one linked reply from {address}, got {answers}")


def first_time(names, project):
    """True if Modelogue was never used here, so separating projects hides no mail and breaks no entry."""
    return scopes.saved() is None and not (scopes.home() / "board.sqlite3").exists() and not any(
        CLIENTS[name].registered(project) or CLIENTS[name].elsewhere(project) or CLIENTS[name].others(project)
        for name in names)


def pairs(values, option):
    choices = {}
    for value in values:
        name, separator, choice = value.partition("=")
        if name.lower() not in DISCUSSIONS or not separator or not choice:
            raise ValueError(f"Use {option} CLIENT=VALUE with {' or '.join(DISCUSSIONS)}")
        choices[name.lower()] = choice
    return choices


def setup(args, ask):
    project = Path(args.project).resolve()
    if not project.is_dir():
        raise ValueError(f"No such project folder: {project}")
    # Claude Code files project settings under the git root.
    found = scopes.repository(project)
    if found:  # Worktrees use the settings of their main repository.
        project = found[1].parent if found[1].name == ".git" else found[0]
    models, efforts = pairs(args.model, "--model"), pairs(args.effort, "--effort")
    if args.profile:
        chosen = [name for name in args.client or DISCUSSIONS if name in DISCUSSIONS]
        efforts = dict.fromkeys(chosen, model_settings.PROFILES[args.profile]) | efforts
    names = list(dict.fromkeys(args.client or CLIENTS))
    found = [name for name in names if find(CLIENTS[name].program)]
    for name in names:
        if name not in found and (args.client or name in DISCUSSIONS):
            print(f"{CLIENTS[name].label}: not found on PATH")
    others = [name for name in OTHERS if find(name)]
    if others:
        print(f"Also on PATH, not supported by setup yet: {', '.join(others)}")
    if not found:
        raise ValueError("Install Claude Code, Codex or Antigravity first.")
    path = Path.home() / ".modelogue/models.json"
    label = args.session
    default = re.sub(r"[^\w .-]+", "-", project.name).strip(" .-") or "main"
    prompting = ask and not args.apply and not args.undo
    if prompting and label is None:
        label = ask(f"Session name [{default}, or keep an existing one]: ").strip() or None
    explicit = label is not None
    label = default if label is None else label
    if not re.fullmatch(r"[\w .-]+", label) or "\n" in label or not label.strip():
        raise ValueError("Use letters, numbers, spaces, dots, dashes or underscores in the session name")
    scope = args.scope
    suggested = scopes.saved() or "global"
    if not scope and suggested == "global" and not args.undo and first_time(found, project):
        suggested = "project"
    if prompting and not scope:
        print("Which sessions should share an inbox?")
        for mode, meaning in scopes.MODES.items():
            print(f"  {mode}: {meaning}")
        scope = ask(f"Inbox scope [{suggested}]: ").strip().lower() or None
        if scope and scope not in scopes.MODES:
            raise ValueError(f"Choose {', '.join(scopes.MODES)}")
    scope = scope or suggested
    kept = scope == (scopes.saved() or "global")
    if prompting:
        print("Optional settings for discussions, where assistants settle one question by themselves. "
              "Press Enter to keep each one.")
        for name in filter(DISCUSSIONS.__contains__, found):
            client = CLIENTS[name].label
            print(f"{client}: " + "\n  ".join(describe_models(name, path, True, f"{client} | {label}")))
            for choices, kind, hint in ((models, "model", "an ID, or default to follow the client"),
                                        (efforts, "profile", f"{', '.join(model_settings.PROFILES)}, or an effort level")):
                answer = "" if name in choices else ask(f"{client} {kind} for discussions ({hint}) [Enter keeps it]: ")
                if answer.strip():
                    choices[name] = answer.strip()
    efforts = {name: model_settings.PROFILES.get(value.lower(), value) for name, value in efforts.items()}

    # Validate every choice before the first change.
    steps, addresses = [], {}
    for name in found:
        client = CLIENTS[name]
        address = f"{client.label} | {label.strip()}"
        entry = None if explicit else client.registered(project)
        addresses[name] = entry and address_of(entry) or address
        if not args.undo:
            steps.append((client.label, *plan_skill(client, False, scope)))
        steps.append((client.label, *plan_server(client, project, address, explicit, args.undo, scope)))
        if not args.undo and (name in models or name in efforts):
            wanted = models.get(name), efforts.get(name)
            profiles = model_settings.choose(path, client.label, *wanted)
            chosen = model_settings.resolve(profiles, client.label)
            same = profiles == model_settings.load(path)
            text = f"discussion model {chosen['model'] or 'client default'}, effort {chosen['effort'] or 'client default'}"
            if addresses[name].lower() in model_settings.load(path):
                text += f". {addresses[name]} has its own setting, which takes priority"
            steps.append((client.label, "ok" if same else "change", text, lambda c=client, w=wanted:
                          model_settings.save(path, model_settings.choose(path, c.label, *w))))
    if args.undo:
        # Remove the links last, because clients that keep an entry may share a folder.
        leaving = [name for name, step in zip(found, steps) if step[1] == "change"]
        for name in found:
            steps.append((CLIENTS[name].label, *plan_unlink(CLIENTS[name], project, scope, leaving)))
    if not args.undo:
        steps.append(("Inbox", "ok" if kept else "change", f"{scope} scope, shared by {scopes.MODES[scope]}",
                      lambda: scopes.save(scope)))
    verbs = {"ok": "nothing to remove" if args.undo else "ready", "skip": "skip",
             "change": "remove" if args.undo else "set up"}
    for client, state, text, _ in steps:
        print(f"{client}: [{verbs[state]}] {text}")
    if not args.undo and not prompting:
        for name in filter(DISCUSSIONS.__contains__, found):
            print(f"{CLIENTS[name].label}: discussions use " + "\n  ".join(describe_models(name, path, args.models, addresses[name])))
    neighbors = {} if args.undo or "claude" not in found else Claude.others(project)
    if scope == "global":
        for name, entry in neighbors.items():
            address = address_of(entry)
            if address and address.lower() == addresses["claude"].lower():
                print(f"Claude: {name} also uses {address}. They share an inbox unless you choose another --session, "
                      "or --scope project.")
    changes = [step for step in steps if step[1] == "change"]
    if not changes:
        print("Nothing to change.")
    elif not args.apply and not (ask and ask("Apply these changes? [y/N]: ").strip().lower() in ("y", "yes")):
        print("Preview only. Repeat with --apply to make these changes.")
        return
    for client, _, text, action in changes:
        print(f"{client}: {action() or f'done, {text}'}")
    if args.undo:
        for name in found:
            for other in CLIENTS[name].others(project):
                print(f"{CLIENTS[name].label}: also set up in {other}. Run --undo there too.")
        return
    ready = {}
    for name in found:
        entry = CLIENTS[name].registered(project)
        address = entry and address_of(entry)
        if address and blocked(entry, scope, project if name == "claude" else None):
            print(f"{CLIENTS[name].label}: this MCP entry does not follow the open folder, so do not use it in {scope} "
                  "scope. See docs/setup.md")
            continue
        if address:
            ready[name] = address
        if address and not args.no_check:
            program = find(entry["command"])
            if not program:
                raise ValueError(f"{entry['command']} was not found on PATH")
            check_server([program, *entry["args"]], address)
            print(f"{CLIENTS[name].label}: handoff passed as {address} on a disposable board")
    for name, entry in neighbors.items():
        if blocked(entry, scope, Path(name)):
            print(f"Claude: {name} has an entry that does not follow the open folder. Run setup there too.")
    if changes:
        print("Restart open client sessions to load the changes.")
        if "antigravity" in ready:
            print("Antigravity: it asks before each Modelogue call. To allow them all, type /permissions in its command "
                  "line and add mcp(modelogue/*) yourself. Setup never changes permissions.")
        if "claude" in ready and "codex" in ready:
            print(f"Then try this in Claude Code: /modelogue Ask {ready['codex']} to review the last commit.")
        elif "claude" in ready:
            print("Then try this in Claude Code: /modelogue Ask Claude | reviewer to review the last commit.\n"
                  "Open a second chat in this project for the review: /modelogue As Claude | reviewer, check my inbox.")


def main(argv=None, ask=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", action="append", choices=list(CLIENTS), help="Limit to this client, repeatable")
    parser.add_argument("--session", help="Session name, by default the project folder name")
    parser.add_argument("--scope", choices=list(scopes.MODES), help="Which sessions share an inbox, for every project")
    parser.add_argument("--project", default=".", help="Project that Claude Code opens (default current folder)")
    parser.add_argument("--model", action="append", default=[], metavar="CLIENT=ID",
                        help="Pin a listed discussion model, or use default to follow the client")
    parser.add_argument("--effort", action="append", default=[], metavar="CLIENT=LEVEL", help="Discussion effort")
    parser.add_argument("--profile", choices=list(model_settings.PROFILES),
                        help="Set low, medium or high effort for every selected client")
    parser.add_argument("--models", action="store_true", help="List each client's cached models and efforts")
    parser.add_argument("--undo", action="store_true", help="Remove what setup added. Mail and settings stay.")
    parser.add_argument("--apply", action="store_true", help="Make the changes without asking")
    parser.add_argument("--no-check", action="store_true", help="Skip the handoff check")
    args = parser.parse_args(argv)
    try:
        setup(args, ask)
    except (EOFError, KeyboardInterrupt):
        print("\nSetup cancelled.")
        return 1
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f"Setup stopped: {error}")
        return 1
    return 0


if __name__ == "__main__":
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")  # Project names can fall outside the system code page.
    # NUL reports itself as a terminal on Windows, so require one for output as well.
    raise SystemExit(main(ask=input if sys.stdin.isatty() and sys.stdout.isatty() else None))
