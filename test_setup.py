# SPDX-License-Identifier: MPL-2.0
"""Check guided setup against stub clients and disposable folders. No client configuration is touched."""
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent / "modelogue/scripts"
sys.path.insert(0, str(SCRIPTS))

import guided_setup
import model_settings
import scopes

REAL_LAUNCHER = guided_setup.launcher

# Behaves like the real commands: Claude refuses to replace an entry and Codex silently overwrites it.
STUB = '''
import json, os, sys
from pathlib import Path
client, args = sys.argv[1], sys.argv[2:]
path = Path(os.environ["CLAUDE_CONFIG_DIR"], ".claude.json") if client == "claude" else Path(os.environ["CODEX_HOME"], "stub.json")
data = json.loads(path.read_text()) if path.exists() else {}
servers = data if client == "codex" else (data.setdefault("projects", {})
    .setdefault(Path.cwd().as_posix(), {}).setdefault("mcpServers", {}))
with open(Path(os.environ["CODEX_HOME"], "calls.txt"), "a") as log: log.write(" ".join([client, *args[:2]]) + "\\n")
if args[1] == "add":
    if client == "claude" and "modelogue" in servers: sys.exit("already exists")
    command = args[args.index("--") + 1:]
    servers["modelogue"] = dict(command=command[0], args=command[1:], env=None)
elif args[1] == "remove":
    # Codex reports success even when there is nothing to remove.
    if servers.pop("modelogue", None) is None and client == "claude": sys.exit("not found")
elif args[1] == "get":
    if "modelogue" not in servers: sys.exit("No MCP server named")
    # Like the real command, this leaves out settings such as tool approvals.
    print(json.dumps(dict(name="modelogue", enabled=True, transport=servers["modelogue"])))
path.write_text(json.dumps(data))
'''

AGY = '''
import json, sys
from pathlib import Path
args = sys.argv[1:]
path = Path.home() / ".gemini/config/mcp_config.json"
data = json.loads((path.read_text() if path.exists() else "") or "{}")
servers = data.setdefault("mcpServers", {})
if args[1] == "add":
    command = args[args.index("--") + 1:]
    servers["modelogue"] = dict(command=command[0], args=command[1:], disabled=False)
elif servers.pop("modelogue", None) is None:
    sys.exit("not found")
path.write_text(json.dumps(data))
'''


class SetupTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        for name in ("home", "claude", "codex", "bin", "my project"):
            (self.root / name).mkdir()
        self.project = self.root / "my project"
        self.settings = self.root / "home/.modelogue/models.json"
        (self.root / "stub.py").write_text(STUB)
        self.stub("claude")
        self.stub("codex")
        home = str(self.root / "home")
        environment = patch.dict(os.environ, HOME=home, USERPROFILE=home, PATH=str(self.root / "bin"),
                                 CLAUDE_CONFIG_DIR=str(self.root / "claude"), CODEX_HOME=str(self.root / "codex"))
        environment.start()
        self.addCleanup(environment.stop)
        launcher = patch.object(guided_setup, "launcher", lambda: [sys.executable, str(guided_setup.SERVER)])
        launcher.start()
        self.addCleanup(launcher.stop)

    def stub(self, name):
        if os.name == "nt":
            (self.root / "bin" / f"{name}.cmd").write_text(
                f'@"{sys.executable}" "{self.root / "stub.py"}" {name} %*\n')
        else:
            path = self.root / "bin" / name
            path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{self.root / "stub.py"}" {name} "$@"\n')
            path.chmod(0o755)

    def run_setup(self, *args, ask=None, code=0):
        output = io.StringIO()
        with redirect_stdout(output):
            result = guided_setup.main(["--project", str(self.project), "--no-check", *args], ask=ask)
        self.assertEqual(result, code, output.getvalue())
        return output.getvalue()

    def entries(self):
        found = {}
        for name, client in guided_setup.CLIENTS.items():
            entry = client.registered(self.project)
            if entry:
                found[name] = guided_setup.address_of(entry)
        return found

    def skills(self):
        return [self.root / "claude/skills/modelogue", self.root / "home/.agents/skills/modelogue"]

    def snapshot(self):
        return {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob("*")
                if p.is_file() and p.name != "calls.txt" and "skills" not in p.parts}

    def antigravity(self, text=None):
        """Add a stand-in for agy, which like the real one overwrites silently. Return its settings file."""
        (self.root / "agy.py").write_text(AGY)
        if os.name == "nt":
            (self.root / "bin/agy.cmd").write_text(f'@"{sys.executable}" "{self.root / "agy.py"}" %*\n')
        else:
            (self.root / "bin/agy").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{self.root / "agy.py"}" "$@"\n')
            (self.root / "bin/agy").chmod(0o755)
        path = self.root / "home/.gemini/config/mcp_config.json"
        path.parent.mkdir(parents=True)
        if text is not None:
            path.write_text(text)
        return path

    def test_antigravity_is_set_up_and_removed(self):
        self.antigravity("")  # A new installation has an empty file.
        output = self.run_setup("--apply", "--session", "demo", "--scope", "project")
        self.assertEqual(self.entries()["antigravity"], "Antigravity | demo")
        self.assertIn("mcp(modelogue/*)", output)
        self.assertIn("Nothing to change", self.run_setup("--apply"))
        self.run_setup("--undo", "--apply")
        self.assertEqual(self.entries(), {})

    def test_antigravity_permissions_are_never_changed(self):
        self.antigravity()
        settings = self.root / "home/.gemini/antigravity-cli/settings.json"
        settings.parent.mkdir()
        settings.write_text('{"model": "x"}')
        self.run_setup("--apply")
        self.assertEqual(settings.read_text(), '{"model": "x"}')

    def test_antigravity_entries_of_others_are_left_alone(self):
        other = json.dumps(dict(mcpServers=dict(modelogue=dict(command="other", args=["x"]))))
        path = self.antigravity(other)
        for options in (["--apply"], ["--undo", "--apply"]):
            self.assertIn("left alone", self.run_setup("--client", "antigravity", *options))
            self.assertEqual(path.read_text(), other)
        path.write_text("{}")
        (self.project / ".agents").mkdir()
        (self.project / ".agents/mcp_config.json").write_text(other)
        self.assertIn(".agents/mcp_config.json", self.run_setup("--client", "antigravity", "--apply"))
        self.assertEqual(path.read_text(), "{}")

    def test_antigravity_alone_needs_no_other_client(self):
        self.antigravity()
        output = self.run_setup("--client", "antigravity", "--apply")
        self.assertEqual(self.entries(), {"antigravity": "Antigravity | my project"})
        self.assertNotIn("discussions use", output)

    def test_antigravity_is_not_offered_for_discussions(self):
        self.antigravity()
        self.assertIn("claude or codex", self.run_setup("--model", "antigravity=x", code=1))
        self.run_setup("--profile", "economy", "--apply")
        self.assertEqual(set(json.loads(self.settings.read_text())), {"claude", "codex"})

    def test_removing_one_client_keeps_a_skill_that_another_uses(self):
        self.antigravity()
        self.run_setup("--apply")
        shared = self.skills()[1]
        self.assertIn("still used by Codex", self.run_setup("--client", "antigravity", "--undo", "--apply"))
        self.assertTrue((shared / "SKILL.md").is_file())
        self.run_setup("--client", "codex", "--undo", "--apply")
        self.assertFalse(os.path.lexists(shared))

    def test_a_shared_skill_stays_for_a_client_that_is_not_on_path(self):
        self.antigravity()
        self.run_setup("--apply")
        for name in ("agy", "codex"):
            program = next((self.root / "bin").glob(f"{name}*"))
            program.rename(self.root / "away")
            other = "codex" if name == "agy" else "antigravity"
            if name == "codex":  # Its commands are gone, so only its settings file can tell.
                (self.root / "codex/config.toml").write_text(
                    '[mcp_servers.modelogue]\ncommand = "python"\n'
                    f"args = ['{guided_setup.SERVER}', '--me', 'Codex | x']\n")
            self.assertIn("still used by", self.run_setup("--client", other, "--undo", "--apply"))
            self.assertTrue((self.skills()[1] / "SKILL.md").is_file())
            (self.root / "away").rename(program)
            self.run_setup("--apply")

    def test_a_shared_skill_stays_for_a_project_entry(self):
        path = self.antigravity()
        self.run_setup("--apply")
        (self.project / ".agents").mkdir()
        path.rename(self.project / ".agents/mcp_config.json")
        self.assertIn("still used by Antigravity", self.run_setup("--client", "codex", "--undo", "--apply"))
        self.assertTrue((self.skills()[1] / "SKILL.md").is_file())

    def test_a_shared_skill_stays_when_an_entry_cannot_be_removed(self):
        path = self.antigravity()
        own = self.project / ".agents/mcp_config.json"
        own.parent.mkdir()
        self.run_setup("--apply")
        entry = path.read_text()

        def move(question):
            path.write_text("{}")
            own.write_text(entry)
            return "y"
        output = self.run_setup("--client", "codex", "--undo", ask=move)
        self.assertIn("still used by Antigravity", output)
        self.assertTrue((self.skills()[1] / "SKILL.md").is_file())
        output = self.run_setup("--undo", "--apply")  # Setup leaves the project's own file alone.
        self.assertIn("still used by Antigravity", output)
        self.assertTrue((self.skills()[1] / "SKILL.md").is_file())
        own.unlink()
        self.run_setup("--undo", "--apply")
        self.assertFalse(os.path.lexists(self.skills()[1]))

    def test_a_shared_skill_stays_when_removing_an_entry_fails(self):
        self.antigravity()
        self.run_setup("--apply")
        with patch.object(guided_setup.Antigravity, "remove", side_effect=OSError("refused")):
            self.run_setup("--undo", "--apply", code=1)
        self.assertTrue((self.skills()[1] / "SKILL.md").is_file())

    def test_an_entry_that_changes_during_the_question_is_kept(self):
        path = self.antigravity("{}")
        other = json.dumps(dict(mcpServers=dict(modelogue=dict(command="other", args=["x"]))))

        def meanwhile(place):
            def ask(question):
                if "Apply" not in question:
                    return ""
                place.parent.mkdir(exist_ok=True)
                place.write_text(other)
                return "y"
            return ask
        options = ("--client", "antigravity", "--scope", "project")
        self.assertIn("changed", self.run_setup(*options, "--session", "demo", ask=meanwhile(path), code=1))
        self.assertEqual(path.read_text(), other)
        path.write_text("{}")
        own = self.project / ".agents/mcp_config.json"
        self.assertIn("changed", self.run_setup(*options, "--session", "demo", ask=meanwhile(own), code=1))
        self.assertEqual(path.read_text(), "{}")
        own.unlink()
        self.run_setup(*options, "--session", "demo", "--apply")
        for change in (["--session", "later"], ["--undo"]):
            before = path.read_text()
            self.assertIn("changed", self.run_setup(*options, *change, ask=meanwhile(path), code=1))
            self.assertEqual(path.read_text(), other)
            path.write_text(before)

    def test_a_missing_antigravity_is_only_mentioned_on_request(self):
        self.assertNotIn("Antigravity", self.run_setup())
        self.assertIn("Antigravity: not found", self.run_setup("--client", "antigravity", code=1))

    def test_preview_changes_nothing(self):
        before = self.snapshot()
        output = self.run_setup("--session", "demo")
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(any(path.exists() for path in self.skills()))
        self.assertIn("Claude | demo", output)
        self.assertIn("--apply", output)

    def test_apply_repeat_and_undo(self):
        self.run_setup("--apply")
        self.assertEqual(self.entries(), {"claude": "Claude | my project", "codex": "Codex | my project"})
        for path in self.skills():
            self.assertTrue((path / "SKILL.md").is_file())
        before = self.snapshot()
        self.assertIn("Nothing to change", self.run_setup("--apply"))
        self.assertEqual(self.snapshot(), before)
        self.run_setup("--undo")
        self.assertEqual(len(self.entries()), 2)
        self.run_setup("--undo", "--apply")
        self.assertEqual(self.entries(), {})
        self.assertFalse(any(os.path.lexists(path) for path in self.skills()))
        self.assertTrue((guided_setup.SKILL / "SKILL.md").is_file())

    def test_other_entries_and_skill_copies_are_left_alone(self):
        (self.root / "codex/stub.json").write_text(json.dumps(
            dict(modelogue=dict(command="other", args=["--me", "x"], env=None))))
        copy = self.skills()[0]
        copy.mkdir(parents=True)
        (copy / "SKILL.md").write_text("mine")
        for options in (["--apply", "--session", "demo"], ["--undo", "--apply"]):
            self.assertIn("left alone", self.run_setup(*options))
            self.assertEqual(json.loads((self.root / "codex/stub.json").read_text())["modelogue"]["command"], "other")
            self.assertEqual((copy / "SKILL.md").read_text(), "mine")

    def test_address_changes_only_on_request(self):
        self.run_setup("--apply", "--session", "first")
        self.run_setup("--apply")
        self.assertEqual(self.entries()["codex"], "Codex | first")
        self.run_setup("--apply", "--session", "second")
        codex = "second" if sys.version_info >= (3, 11) else "first"
        self.assertEqual(self.entries(), {"claude": "Claude | second", "codex": f"Codex | {codex}"})

    @unittest.skipUnless(sys.version_info >= (3, 11), "Changing a Codex address needs tomllib")
    def test_failed_address_change_restores_the_entry(self):
        self.run_setup("--apply", "--session", "first")
        codex, calls = guided_setup.Codex, []

        def add(project, command, original=codex.add):
            calls.append(command)
            if len(calls) == 1:
                raise ValueError("add failed")
            original(project, command)

        with patch.object(codex, "add", staticmethod(add)):
            self.assertIn("add failed", self.run_setup("--apply", "--session", "second", "--client", "codex", code=1))
        self.assertEqual(self.entries()["codex"], "Codex | first")

    def edit_entries(self, change, *clients):
        """Customize entries as a user would."""
        codex, claude = self.root / "codex/stub.json", self.root / "claude/.claude.json"
        if not clients or "codex" in clients:
            data = json.loads(codex.read_text())
            change(data["modelogue"])
            codex.write_text(json.dumps(data))
        if clients and "claude" not in clients:
            return
        data = json.loads(claude.read_text())
        for project in data["projects"].values():
            change(project["mcpServers"]["modelogue"])
        claude.write_text(json.dumps(data))

    def test_customized_entries_are_never_rewritten(self):
        def pinned(entry):
            entry["args"][:0] = ["--with", "mcp>=1.28,<3"]

        for change in (pinned, lambda entry: entry["args"].extend(["--discuss-turns", "2"]),
                       lambda entry: entry.update(env={"KEEP": "1"}), lambda entry: entry.update(timeout=9),
                       lambda entry: entry.update(tool_timeout_sec=9)):
            self.run_setup("--apply", "--session", "first")
            self.edit_entries(change)
            before = self.snapshot()
            self.assertEqual(self.run_setup("--apply", "--session", "second").count("left alone"), 2)
            self.assertEqual(self.snapshot(), before)
            self.run_setup("--undo", "--apply")
            self.assertEqual(self.entries(), {})

    def test_codex_settings_missing_from_its_output_are_kept(self):
        self.run_setup("--apply", "--client", "codex", "--session", "first")
        command, *args = self.commands()["codex"]
        (self.root / "codex/config.toml").write_text(
            f"[mcp_servers.modelogue]\ncommand = {json.dumps(command)}\nargs = {json.dumps(args)}\n"
            'enabled = true\ndefault_tools_approval_mode = "prompt"\n'
            '[mcp_servers.modelogue.tools.send]\napproval_mode = "approve"\n')
        output = self.run_setup("--apply", "--client", "codex", "--session", "second")
        self.assertIn("left alone", output)
        self.assertEqual(self.entries(), {"codex": "Codex | first"})
        output = self.run_setup("--undo", "--client", "codex")
        if sys.version_info >= (3, 11):
            self.assertIn("including its default_tools_approval_mode, tools", output)

    @unittest.skipUnless(os.name == "nt", "Only Windows searches the current folder")
    def test_programs_in_the_current_folder_are_never_used(self):
        for name in ("claude", "codex"):
            (self.project / f"{name}.cmd").write_text("@echo planted> planted.txt\n")
        environment = dict(os.environ, PATH=os.environ["PATH"] + os.pathsep + self.uv())
        environment.pop("NODEFAULTCURRENTDIRECTORYINEXEPATH", None)  # os.environ uppercases names.
        result = subprocess.run([sys.executable, guided_setup.__file__, "--session", "demo"], cwd=self.project,
                                stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", env=environment)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.project / "planted.txt").exists())

    @unittest.skipUnless(os.name == "nt", "Only Windows searches the current folder")
    def test_batch_clients_do_not_start_programs_from_the_project(self):
        # Clients installed by npm start node by its short name.
        (self.root / "tools").mkdir()
        (self.root / "tools/helper.cmd").write_text(f'@"{sys.executable}" "{self.root / "stub.py"}" %*\n')
        (self.root / "bin/codex.cmd").write_text("@helper codex %*\n")
        (self.project / "helper.cmd").write_text('@echo planted> "%~dp0planted.txt"\n')
        path = os.pathsep.join([str(self.root / "bin"), str(self.root / "tools"), os.environ["SYSTEMROOT"] + "\\System32"])
        with patch.dict(os.environ, PATH=path):
            os.environ.pop("NODEFAULTCURRENTDIRECTORYINEXEPATH", None)
            self.run_setup("--apply", "--client", "codex")
        self.assertFalse((self.project / "planted.txt").exists())

    @unittest.skipUnless(sys.version_info >= (3, 11), "Reading Codex settings needs tomllib")
    def test_codex_project_entries_are_respected(self):
        entry = dict(command="uv", args=["python", str(guided_setup.SERVER), "--me", "Codex | shared"])
        (self.project / ".codex").mkdir()
        (self.project / ".codex/config.toml").write_text(
            f"[mcp_servers.modelogue]\ncommand = 'uv'\nargs = {json.dumps(entry['args'])}\n")
        # Codex merges project settings into what it reports.
        (self.root / "codex/stub.json").write_text(json.dumps(dict(modelogue=entry)))
        before = self.snapshot()
        for options in (["--session", "mine"], ["--undo"]):
            output = self.run_setup("--apply", "--client", "codex", *options)
            self.assertIn(".codex", output)
            self.assertIn("left alone", output)
        self.assertEqual(self.snapshot(), before)

    def test_changes_that_do_not_take_effect_are_reported(self):
        with patch.object(guided_setup.Codex, "add", staticmethod(lambda project, command: None)):
            self.assertIn("did not take effect", self.run_setup("--apply", "--client", "codex", code=1))

    @unittest.skipUnless(sys.version_info >= (3, 11), "Changing a Codex address needs tomllib")
    def test_interrupted_address_change_restores_the_entry(self):
        self.run_setup("--apply", "--client", "codex", "--session", "first")
        codex, calls = guided_setup.Codex, []

        def add(project, command, original=codex.add):
            calls.append(command)
            if len(calls) == 1:
                raise KeyboardInterrupt
            original(project, command)

        with patch.object(codex, "add", staticmethod(add)):
            self.run_setup("--apply", "--session", "second", "--client", "codex", code=1)
        self.assertEqual(self.entries()["codex"], "Codex | first")

    def test_unreadable_project_settings_name_the_file(self):
        path = self.project / ".mcp.json"
        for content in ("{", "[]"):
            path.write_text(content)
            self.assertIn(".mcp.json", self.run_setup("--apply", "--client", "claude", code=1))
        path.write_text("{}", encoding="utf-8-sig")
        self.run_setup("--apply", "--client", "claude")

    @unittest.skipUnless(sys.version_info >= (3, 11), "Reading Codex settings needs tomllib")
    def test_an_empty_tool_list_is_a_setting(self):
        self.run_setup("--apply", "--client", "codex", "--session", "first")
        (self.root / "codex/config.toml").write_text('[mcp_servers.modelogue]\nenabled_tools = []\n')
        self.assertIn("left alone", self.run_setup("--apply", "--client", "codex", "--session", "second"))

    @unittest.skipUnless(sys.version_info >= (3, 11), "Reading Codex settings needs tomllib")
    def test_undo_never_removes_an_entry_codex_did_not_report(self):
        self.run_setup("--apply", "--client", "codex", "--session", "first")
        command, *arguments = self.commands()["codex"]
        same = f"[mcp_servers.modelogue]\ncommand = {json.dumps(command)}\nargs = {json.dumps(arguments)}\n"
        for own, reported in (('[mcp_servers.modelogue]\ncommand = "other"\n', {}), (same, dict(cwd="elsewhere"))):
            (self.root / "codex/config.toml").write_text(own)
            self.edit_entries(lambda entry: entry.update(reported), "codex")
            before = self.snapshot()
            for args in (["--undo"], ["--session", "second"]):
                self.assertIn("another settings file", self.run_setup("--apply", "--client", "codex", *args))
                self.assertEqual(self.snapshot(), before)

    def test_older_entries_that_follow_project_settings_are_reported(self):
        entry = dict(command="uv", args=["run", "--no-project", "python", str(guided_setup.SERVER), "--me", "Codex | old"])
        (self.root / "codex/stub.json").write_text(json.dumps(dict(modelogue=entry)))
        before = self.snapshot()
        self.assertIn("--directory", self.run_setup("--apply", "--client", "codex"))
        self.assertEqual(self.snapshot(), {**self.snapshot(), **before})
        entry["args"][1:1] = ["--directory", str(guided_setup.SKILL)]
        (self.root / "codex/stub.json").write_text(json.dumps(dict(modelogue=entry)))
        self.assertNotIn("--directory", self.run_setup("--apply", "--client", "codex"))

    def test_undo_names_other_projects(self):
        other = self.root / "other"
        other.mkdir()
        self.run_setup("--apply", "--client", "claude")
        self.run_setup("--apply", "--client", "claude", "--project", str(other))
        self.assertIn("my project", self.run_setup("--undo", "--apply", "--client", "claude", "--project", str(other)))
        self.assertNotIn("other", self.run_setup("--undo", "--client", "claude").replace("another", ""))

    def test_undo_removes_entries_for_a_folder_that_moved(self):
        self.run_setup("--apply", "--session", "first")
        gone = self.root / "gone/modelogue"
        self.edit_entries(lambda entry: entry.update(
            args=[str(gone / "scripts/mcp_server.py") if arg == str(guided_setup.SERVER) else arg for arg in entry["args"]]))
        for path in self.skills():
            guided_setup.unlink(path)
        gone.mkdir(parents=True)
        with patch.object(guided_setup, "SKILL", gone):
            for path in self.skills():
                guided_setup.link(path)
        gone.rmdir()
        self.assertEqual(self.run_setup("--apply").count("no longer exists"), 4)
        self.run_setup("--undo", "--apply")
        self.assertFalse(any(os.path.lexists(path) for path in self.skills()))
        self.assertIn("not registered", self.run_setup("--undo"))
        self.run_setup("--apply")
        self.assertEqual(len(self.entries()), 2)

    def commands(self):
        return {name: [entry["command"], *entry["args"]] for name, client in guided_setup.CLIENTS.items()
                if (entry := client.registered(self.project))}

    def older_entries(self):
        """Write the entries that setup created before it could separate inboxes."""
        self.run_setup("--apply", "--session", "first", "--scope", "global")
        self.edit_entries(lambda entry: entry.update(args=entry["args"][:entry["args"].index("--folder")]))

    def test_new_users_start_with_separate_projects(self):
        self.assertIn("project scope", self.run_setup("--apply"))
        self.assertEqual(scopes.saved(), "project")

    def test_new_users_can_keep_the_suggestion_with_enter(self):
        prompts = []

        def ask(prompt):
            prompts.append(prompt)
            return "y" if "Apply" in prompt else ""

        self.run_setup(ask=ask)
        self.assertTrue(any("[project]" in prompt for prompt in prompts))
        self.assertEqual(scopes.saved(), "project")

    def test_existing_users_stay_on_global(self):
        board = self.root / "home/.modelogue/board.sqlite3"
        board.parent.mkdir()
        board.write_bytes(b"")
        self.assertIn("global scope", self.run_setup("--apply"))
        self.assertIsNone(scopes.saved())
        board.unlink()
        # An entry without any mail is also an existing installation.
        self.assertIn("global scope", self.run_setup("--apply"))

    def test_scope_is_saved_and_servers_follow_the_open_folder(self):
        self.assertIn("project", self.run_setup("--apply", "--scope", "project"))
        self.assertEqual(scopes.saved(), "project")
        for command in self.commands().values():
            self.assertEqual(command[-2:], ["--folder", "."])
        self.run_setup("--apply")
        self.assertEqual(scopes.saved(), "project")

    def test_scope_preview_and_undo_leave_the_choice_alone(self):
        self.run_setup("--scope", "directory")
        self.assertIsNone(scopes.saved())
        self.run_setup("--apply", "--scope", "directory")
        self.run_setup("--undo", "--apply")
        self.assertEqual(scopes.saved(), "directory")

    def test_scope_can_be_chosen_when_asked(self):
        answers = {"Inbox": "Directory", "Apply": "y"}
        self.run_setup(ask=lambda prompt: next((v for k, v in answers.items() if k in prompt), ""))
        self.assertEqual(scopes.saved(), "directory")
        self.assertIn("Choose", self.run_setup(ask=lambda prompt: "team" if "Inbox" in prompt else "", code=1))

    @unittest.skipUnless(sys.version_info >= (3, 11), "Changing a Codex entry needs tomllib")
    def test_older_entries_change_only_when_a_scope_needs_it(self):
        self.older_entries()
        before = self.commands()
        self.run_setup("--apply")
        self.assertEqual(self.commands(), before)
        self.assertIn("follow the open folder", self.run_setup("--apply", "--scope", "project"))
        self.assertEqual(self.entries(), {"claude": "Claude | first", "codex": "Codex | first"})
        for command in self.commands().values():
            self.assertEqual(command[-2:], ["--folder", "."])

    def test_customized_older_entries_are_explained(self):
        self.older_entries()
        self.edit_entries(lambda entry: entry["args"].extend(["--discuss-turns", "4"]))
        before = self.commands()
        output = self.run_setup("--apply", "--scope", "project")
        self.assertEqual(output.count("--folder"), 2)
        self.assertEqual(self.commands(), before)

    def test_servers_that_would_not_start_are_reported(self):
        self.older_entries()
        self.edit_entries(lambda entry: entry["args"].extend(["--discuss-turns", "4"]))
        output = self.run_setup("--apply", "--scope", "project")
        self.assertEqual(output.count("does not follow the open folder"), 2)
        self.assertNotIn("/modelogue Ask", output)
        # uv --directory moves the server, so a relative folder no longer means the open project.
        self.edit_entries(lambda entry: entry.update(args=["--directory", "x", *entry["args"], "--folder", "."]))
        self.assertEqual(self.run_setup("--apply").count("does not follow the open folder"), 2)

    def test_entries_tied_to_one_folder_are_reported(self):
        self.run_setup("--apply", "--scope", "project")
        self.assertNotIn("does not follow", self.run_setup("--apply"))
        original = self.commands()["codex"][1:]
        tied = [dict(cwd=str(self.root)), dict(args=["--directory=x", *original]),
                dict(args=[*original[:-2], f"--folder={self.root}"]), dict(args=[*original[:-1], str(self.project)]),
                dict(args=[*original[:-1], ".."])]
        for change in tied:
            self.edit_entries(lambda entry: entry.update(dict(args=original, cwd=None) | change), "codex")
            self.assertIn("Codex: this MCP entry does not follow the open folder", self.run_setup("--apply"), change)
        self.edit_entries(lambda entry: entry["args"].__setitem__(-1, str(self.project / "nested")), "claude")
        self.assertIn("Claude: this MCP entry does not follow", self.run_setup("--apply"))
        # Claude has one entry per project, so naming that project is fine.
        self.edit_entries(lambda entry: entry["args"].__setitem__(-1, str(self.project)), "claude")
        self.assertNotIn("Claude: this MCP entry does not follow", self.run_setup("--apply"))

    def test_shared_entries_that_would_not_start_are_reported(self):
        entry = dict(command="uv", args=["python", str(guided_setup.SERVER), "--me", "Claude | compose"])
        (self.project / ".mcp.json").write_text(json.dumps(dict(mcpServers=dict(modelogue=entry))))
        self.assertIn("does not follow the open folder", self.run_setup("--client", "claude", "--scope", "project"))

    def test_other_projects_are_named_when_they_matter(self):
        other = self.root / "other/my project"
        other.mkdir(parents=True)
        self.run_setup("--apply", "--client", "claude", "--scope", "global", "--project", str(other))
        self.assertIn("also uses Claude | my project", self.run_setup("--client", "claude"))
        self.assertNotIn("also uses", self.run_setup("--client", "claude", "--session", "unique"))
        self.assertNotIn("Run setup there too", self.run_setup("--client", "claude", "--scope", "project", "--apply"))
        self.run_setup("--apply", "--client", "claude", "--scope", "global")
        self.edit_entries(lambda entry: entry.update(args=entry["args"][:entry["args"].index("--folder")]), "claude")
        output = self.run_setup("--apply", "--client", "claude", "--scope", "project")
        self.assertNotIn("also uses", output)
        self.assertIn("Run setup there too", output)

    def test_worktrees_use_the_entry_of_their_repository(self):
        git = self.project / ".git"
        (git / "worktrees/side").mkdir(parents=True)
        (git / "worktrees/side/commondir").write_text("../..\n")
        side = self.root / "side"
        side.mkdir()
        (side / ".git").write_text(f"gitdir: {(git / 'worktrees/side').as_posix()}\n")
        self.run_setup("--apply", "--project", str(side))
        self.assertEqual(self.entries(), {"claude": "Claude | my project", "codex": "Codex | my project"})

    def test_old_skill_copies_are_reported_for_separate_inboxes(self):
        copy = self.root / "claude/skills/modelogue"
        copy.mkdir(parents=True)
        self.assertNotIn("ignores", self.run_setup("--client", "claude", "--scope", "global"))
        self.assertIn("ignores", self.run_setup("--client", "claude", "--scope", "project"))

    def test_another_python_is_not_a_custom_setting(self):
        def launcher(python):
            return lambda: ["uv", "run", "--project", str(guided_setup.SKILL), "--python", python, "python", str(guided_setup.SERVER)]
        with patch.object(guided_setup, "launcher", launcher(os.path.abspath("old"))):
            self.run_setup("--apply", "--client", "claude", "--session", "first")
        with patch.object(guided_setup, "launcher", launcher(os.path.abspath("new"))):
            self.run_setup("--apply", "--client", "claude", "--session", "second")
        self.assertEqual(self.entries(), {"claude": "Claude | second"})

    def test_uv_keeps_the_open_folder_without_trusting_it(self):
        with patch.object(guided_setup, "find", lambda name: "uv"):
            command = REAL_LAUNCHER()
        self.assertEqual(command[command.index("--project") + 1], str(guided_setup.SKILL))
        self.assertTrue(os.path.isabs(command[command.index("--python") + 1]))
        self.assertNotIn("--directory", command)
        entry = dict(command="uv", args=command[1:])
        self.assertFalse(guided_setup.follows_project(entry))
        entry["args"][entry["args"].index("--python") + 1] = "3.14"
        self.assertTrue(guided_setup.follows_project(entry))

    def test_uv_can_choose_an_sdk_for_the_oldest_python(self):
        # The MCP SDK needs Python 3.11 from version 2.4, and Modelogue supports 3.10.
        with patch.object(guided_setup, "find", lambda name: "uv"):
            command = REAL_LAUNCHER()
        self.assertEqual(command[command.index("--with") + 1], "mcp~=2.0")

    def test_ends_with_a_message_to_try(self):
        self.assertIn("/modelogue Ask Codex | demo", self.run_setup("--apply", "--session", "demo"))
        self.assertNotIn("/modelogue Ask", self.run_setup("--session", "demo"))

    @unittest.skipUnless(os.name == "nt", "Batch files only exist on Windows")
    def test_batch_clients_in_unusual_folders(self):
        folder = self.root / "Tom&Jerry(1)"
        (self.root / "bin").rename(folder)
        with patch.dict(os.environ, PATH=str(folder)):
            self.run_setup("--apply")
            self.assertEqual(len(self.entries()), 2)

    @unittest.skipUnless(os.name == "nt", "Batch files only exist on Windows")
    def test_batch_clients_refuse_unsafe_paths(self):
        for unsafe in ("C:\\R&D\\mcp_server.py", "C:\\100%\\mcp_server.py", "mcp<3"):
            with patch.object(guided_setup, "launcher", lambda: [sys.executable, unsafe]):
                self.assertIn("batch file", self.run_setup("--apply", code=1))
        self.assertEqual(self.entries(), {})

    def test_entries_in_other_claude_scopes_are_respected(self):
        entry = dict(command="uv", args=["python", str(guided_setup.SERVER), "--me", "Claude | compose"])
        shared = self.project / ".mcp.json"
        user = self.root / "claude/.claude.json"
        for path in (shared, user):
            path.write_text(json.dumps(dict(mcpServers=dict(modelogue=entry))))
            output = self.run_setup("--apply", "--client", "claude")
            self.assertIn("Claude | compose", output)
            self.assertIn("left alone", output)
            self.assertEqual(self.entries(), {})
            if path == shared:
                path.unlink()
        self.assertIn("overrides", self.run_setup("--apply", "--client", "claude", "--session", "here"))
        self.assertEqual(self.entries(), {"claude": "Claude | here"})

    def test_finds_the_entry_among_duplicate_project_keys(self):
        self.run_setup("--apply", "--client", "claude")
        path = self.root / "claude/.claude.json"
        data = json.loads(path.read_text())
        data["projects"] = {str(self.project) + os.sep: {}, **data["projects"]}
        path.write_text(json.dumps(data))
        self.assertIn("Nothing to change", self.run_setup("--apply", "--client", "claude"))

    def test_shared_skill_folder_and_repeated_client(self):
        shared = self.root / "claude/skills"
        shared.mkdir()
        (self.root / "home/.agents").mkdir()
        with patch.object(guided_setup.Codex, "skill", staticmethod(lambda: shared / "modelogue")):
            self.run_setup("--apply", "--client", "claude", "--client", "claude", "--client", "codex")
            self.assertEqual(len(self.entries()), 2)
            self.run_setup("--undo", "--apply")
            self.assertEqual(self.entries(), {})

    def test_session_settings_are_reported_over_client_settings(self):
        self.catalog("sol", "terra")
        self.settings.parent.mkdir()
        self.settings.write_text('{"Codex | demo": {"model": "terra"}}')
        output = self.run_setup("--apply", "--client", "codex", "--session", "demo", "--model", "codex=sol")
        self.assertIn("Codex | demo has its own setting", output)
        self.assertIn("model terra", output)

    def test_non_latin_project_folder(self):
        project = self.root / "\u043f\u0440\u043e\u0435\u043a\u0442"
        project.mkdir()
        result = subprocess.run([sys.executable, guided_setup.__file__, "--project", str(project), "--undo"],
                                stdin=subprocess.DEVNULL, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = subprocess.run([sys.executable, guided_setup.__file__, "--project", str(project), "--client", "claude"],
                                stdin=subprocess.DEVNULL, capture_output=True,
                                env=dict(os.environ, PATH=os.environ["PATH"] + os.pathsep + self.uv()))
        self.assertIn(project.name, result.stdout.decode("utf-8"))

    def test_subfolders_use_the_git_root(self):
        (self.project / ".git").mkdir()
        (self.project / "sub").mkdir()
        self.run_setup("--apply", "--project", str(self.project / "sub"))
        self.assertEqual(self.entries()["claude"], "Claude | my project")

    def test_client_selection_and_missing_clients(self):
        self.run_setup("--apply", "--client", "codex")
        self.assertEqual(list(self.entries()), ["codex"])
        for path in (self.root / "bin").iterdir():
            path.unlink()
        self.run_setup("--apply", code=1)

    def test_rejects_unsafe_labels(self):
        for label in ("a | b", 'a"b', "%PATH%", "a&b", "", "x\n"):
            self.run_setup("--apply", "--session", label, code=1)
        self.assertEqual(self.entries(), {})

    def catalog(self, *models):
        (self.root / "codex/models_cache.json").write_text(json.dumps(dict(fetched_at="2026-01-01", models=[
            dict(slug=name, visibility="list", default_reasoning_level="medium",
                 supported_reasoning_levels=[dict(effort="low"), dict(effort="medium")]) for name in models])))

    def test_models_change_only_on_request(self):
        self.catalog("sol", "terra")
        self.run_setup("--apply")
        self.assertFalse(self.settings.exists())
        self.run_setup("--model", "codex=sol")
        self.assertFalse(self.settings.exists())
        self.run_setup("--apply", "--model", "codex=sol", "--effort", "codex=low")
        self.assertEqual(model_settings.load(self.settings), {"codex": {"model": "sol", "effort": "low"}})
        before = self.settings.read_bytes()
        self.run_setup("--apply", "--model", "codex=unknown", code=1)
        self.run_setup("--apply", "--effort", "codex=max", code=1)
        self.catalog("terra")
        self.assertIn("sol is not in", self.run_setup("--apply"))
        self.assertEqual(self.settings.read_bytes(), before)
        self.run_setup("--apply", "--model", "codex=default")
        self.assertEqual(model_settings.load(self.settings)["codex"], {"model": None, "effort": "low"})

    def test_profile_applies_to_each_client(self):
        self.run_setup("--apply", "--profile", "balanced", "--effort", "codex=low")
        self.assertEqual(model_settings.load(self.settings),
                         {"claude": {"effort": "medium"}, "codex": {"effort": "low"}})

    def test_rejected_choice_changes_nothing(self):
        self.catalog("sol")
        self.run_setup("--apply", "--model", "codex=unknown", code=1)
        self.assertEqual(self.entries(), {})

    def test_provider_suggestion_is_shown(self):
        self.catalog("sol")
        output = self.run_setup("--client", "codex", "--models")
        self.assertIn("sol", output)
        self.assertIn("suggests medium", output)

    def test_prompts_then_confirms(self):
        self.catalog("sol")
        answers = {"Session name": "typed", "Codex model": "sol", "Codex profile": "Economy", "Apply": "y"}

        def ask(prompt):
            return next((v for k, v in answers.items() if k in prompt), "")

        self.run_setup(ask=ask)
        self.assertEqual(self.entries()["codex"], "Codex | typed")
        self.assertEqual(model_settings.load(self.settings), {"codex": {"model": "sol", "effort": "low"}})
        self.run_setup("--undo", ask=lambda prompt: "")
        self.assertEqual(len(self.entries()), 2)

    def test_no_terminal_previews(self):
        # NUL reports itself as a terminal on Windows.
        result = subprocess.run([sys.executable, guided_setup.__file__, "--project", str(self.project), "--undo"],
                                stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = subprocess.run([sys.executable, guided_setup.__file__, "--project", str(self.project), "--session",
                                 "demo", "--client", "claude"], stdin=subprocess.DEVNULL, capture_output=True,
                                encoding="utf-8", env=dict(os.environ, PATH=os.environ["PATH"] + os.pathsep + self.uv()))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Preview only", result.stdout)

    def uv(self):
        """The preview only needs to find a launcher, never to run it."""
        name = "uv.cmd" if os.name == "nt" else "uv"
        path = self.root / "tools" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("")
        path.chmod(0o755)
        return str(path.parent)

    def test_one_client_gets_a_first_request_to_try(self):
        output = self.run_setup("--apply", "--session", "demo", "--client", "claude")
        self.assertIn("/modelogue Ask Claude | reviewer to review the last commit", output)
        self.assertIn("/modelogue As Claude | reviewer, check my inbox", output)

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "MCP SDK unavailable")
    def test_check_completes_a_handoff_off_the_real_board(self):
        output = io.StringIO()
        with redirect_stdout(output):
            code = guided_setup.main(["--project", str(self.project), "--apply", "--session", "demo"])
        self.assertEqual(code, 0, output.getvalue())
        self.assertEqual(output.getvalue().count("handoff passed"), 2)
        self.assertFalse((self.root / "home/.modelogue/board.sqlite3").exists())
        self.assertFalse((self.root / "home/.modelogue/inboxes").exists())


if __name__ == "__main__":
    unittest.main()
