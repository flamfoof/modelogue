# SPDX-License-Identifier: MPL-2.0
"""Keep the documentation in step with the code. Examples run on a disposable board."""
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPTS = ROOT / "modelogue/scripts"
PAGES = [ROOT / "README.md", ROOT / "CONTRIBUTING.md", ROOT / "SECURITY.md", *sorted((ROOT / "docs").glob("*.md"))]
COMMANDS = ("inbox", "history", "send", "reply", "ack", "list", "sessions", "leave", "inboxes", "archive", "restore",
            "delete", "models", "converse", "scope", "wake", "alerts", "rename", "idle")


def text(path):
    return path.read_text(encoding="utf-8")


def anchors(path):
    """Heading anchors as GitHub generates them."""
    prose = re.sub(r"^```.*?^```", "", text(path), flags=re.MULTILINE | re.DOTALL)
    return {re.sub(r"[^\w\- ]", "", title.lower()).strip().replace(" ", "-")
            for title in re.findall(r"^#+ (.+)$", prose, re.MULTILINE)}


def options(script, *args):
    result = subprocess.run([sys.executable, SCRIPTS / script, *args, "--help"], capture_output=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    return set(re.findall(r"(?<![\w-])--[a-z][a-z-]*", result.stdout)) - {"--help"}


class DocsTest(unittest.TestCase):
    def test_links_and_anchors_resolve(self):
        for page in PAGES:
            for target in re.findall(r"\]\(([^)\s]+)\)", text(page)):
                if re.match(r"[a-z]+:", target):
                    continue
                name, _, anchor = target.partition("#")
                path = (page.parent / name).resolve() if name else page
                self.assertTrue(path.exists(), f"{page.name}: {target}")
                if anchor:
                    self.assertIn(anchor, anchors(path), f"{page.name}: {target}")

    def test_the_skill_stays_short_and_its_links_work(self):
        skill = ROOT / "modelogue/SKILL.md"
        # Assistants read all of it for every request, so rarely needed parts belong in references.
        self.assertLess(len(text(skill).split()), 650)
        pages = [skill, *(ROOT / "modelogue/references").glob("*.md")]
        for page in pages:
            # Assistants copy addresses from the raw text, so an escaped pipe would end up in them.
            self.assertNotIn("\\|", text(page), page.name)
            for target in re.findall(r"\]\(([^)\s]+)\)", text(page)):
                self.assertTrue((page.parent / target).exists(), f"{page.name}: {target}")
            if page != skill:
                self.assertIn(f"references/{page.name}", text(skill))
        known = set(COMMANDS)
        for page in pages:
            for command in re.findall(r"^- [^`:]+: `(\w+)", text(page), re.MULTILINE):
                self.assertIn(command, known, page.name)

    def test_every_page_is_reachable_from_the_readme(self):
        for page in (ROOT / "docs").glob("*.md"):
            self.assertIn(f"docs/{page.name}", text(ROOT / "README.md"))

    def test_reference_covers_every_command_and_option(self):
        reference = text(ROOT / "docs/commands.md")
        help_text = subprocess.run([sys.executable, SCRIPTS / "board.py", "--help"], capture_output=True,
                                   encoding="utf-8").stdout
        listed = max(re.findall(r"\{([a-z,]+)\}", help_text), key=len).split(",")
        for option in ("--scope", "--folder"):
            self.assertIn(f"| `{option} ", reference.split("### inbox")[0])
        self.assertEqual(set(listed), set(COMMANDS))
        for command in COMMANDS:
            section = re.search(rf"^### {command}\n(.*?)(?=^##|\Z)", reference, re.MULTILINE | re.DOTALL)
            self.assertTrue(section, command)
            for option in options("board.py", "--me", "A", command):
                self.assertIn(f"`{option}", section[1], f"{command} {option}")
        for script in ("guided_setup.py", "mcp_server.py", "benchmark.py", "dashboard.py"):
            for option in options(script):
                self.assertIn(f"`{option}", reference, f"{script} {option}")

    def test_mcp_tools_are_documented(self):
        reference = text(ROOT / "docs/commands.md")
        for tool in re.findall(r"async def (\w+)\(", text(SCRIPTS / "mcp_server.py")):
            if tool != "respond":
                self.assertIn(f"| `{tool}` |", reference)

    def test_configuration_examples_parse(self):
        for page in PAGES:
            for block in re.findall(r"^```json\n(.*?)^```", text(page), re.MULTILINE | re.DOTALL):
                json.loads(block)

    def test_uv_server_examples_ignore_project_settings(self):
        for page in PAGES:
            for block in re.findall(r"^```(?:json|toml)\n(.*?)^```", text(page), re.MULTILINE | re.DOTALL):
                if "mcp_server.py" in block:
                    self.assertIn('"--directory"', block, page.name)

    def test_command_line_example_runs(self):
        section = text(ROOT / "README.md").split("### From the command line")[1]
        block = re.search(r"^```\w*\n(.*?)^```", section, re.MULTILINE | re.DOTALL)[1]
        outputs = []
        with tempfile.TemporaryDirectory() as home:
            for line in block.strip().splitlines():
                command = shlex.split(line)
                self.assertEqual(command[0], "python")
                result = subprocess.run([sys.executable, *command[1:]], cwd=ROOT, capture_output=True, encoding="utf-8",
                                        env=dict(os.environ, HOME=home, USERPROFILE=home))
                self.assertEqual(result.returncode, 0, result.stderr)
                outputs.append(json.loads(result.stdout))
        self.assertEqual(outputs[-1][0]["reply_to"], outputs[0]["queued"])


if __name__ == "__main__":
    unittest.main()
