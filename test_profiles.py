# SPDX-License-Identifier: MPL-2.0
"""Check communication profiles and the benchmark with stub clients. No model runs."""
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent / "modelogue/scripts"
sys.path.insert(0, str(SCRIPTS))

import benchmark
import board
import conversation
import model_settings


class Disposable(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.settings = self.home / ".modelogue/models.json"
        environment = patch.dict(os.environ, HOME=folder.name, USERPROFILE=folder.name,
                                 CLAUDE_CONFIG_DIR=folder.name, CODEX_HOME=folder.name)
        environment.start()
        self.addCleanup(environment.stop)


class ProfileTest(Disposable):
    def models(self, me, *args, code=0):
        result = subprocess.run([sys.executable, SCRIPTS / "board.py", "--me", me, "models", *args],
                                capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, code, result.stderr)
        return json.loads(result.stdout) if not code else result.stderr

    def write(self, **profiles):
        self.settings.parent.mkdir(exist_ok=True)
        self.settings.write_text(json.dumps(profiles))

    def test_profiles_set_effort_and_keep_the_model(self):
        self.write(Codex={"model": "pinned"})
        for name, effort in (("economy", "low"), ("balanced", "medium"), ("performance", "high")):
            saved = self.models("Codex", "--profile", name)
            self.assertEqual((saved["model"], saved["effort"], saved["profile"]), ("pinned", effort, name))
            self.assertEqual(self.models("Codex")["profile"], name)

    def test_other_settings_are_custom(self):
        self.assertEqual(self.models("Claude")["profile"], "economy")
        self.assertEqual(self.models("Codex")["profile"], "custom")
        self.write(Claude={"effort": "max"})
        self.assertEqual(self.models("Claude")["profile"], "custom")

    def test_a_session_profile_still_inherits_the_client_model(self):
        self.write(Claude={"model": "first"})
        self.models("Claude | review", "--profile", "performance")
        self.write(**{**json.loads(self.settings.read_text()), "claude": {"model": "second"}})
        self.assertEqual(self.models("Claude | review")["model"], "second")
        self.assertEqual(self.models("Claude | review")["effort"], "high")

    def test_unsupported_choices_change_nothing(self):
        (self.home / "models_cache.json").write_text(json.dumps(dict(fetched_at="today", models=[
            dict(slug="small", visibility="list", supported_reasoning_levels=[dict(effort="low")])])))
        self.write(Codex={"model": "small"})
        before = self.settings.read_bytes()
        self.assertIn("does not list effort high", self.models("Codex", "--profile", "performance", code=2))
        self.models("Codex", "--profile", "local", code=2)
        self.models("Codex", "--profile", "economy", "--effort", "low", code=2)
        self.models("Codex", "--profile", "economy", "--list", code=2)
        self.assertEqual(self.settings.read_bytes(), before)


class BenchmarkTest(Disposable):
    def setUp(self):
        super().setUp()
        self.output = self.home / "result.json"
        self.calls = []
        self.missing = None

    def run_benchmark(self, *args, answer=None, usage=10, code=0, answer_with=None):
        """Answer every task correctly unless told otherwise."""
        def ask(address, task, proposal, remaining, context=None, *, turn):
            self.calls.append((address, turn["requested"]))
            turn["reported_cost_usd"] = 0.5
            expected = next(t.answer for t in benchmark.TASKS if t.prompt in task)
            text = "AGREE" if proposal else f"Because.\nANSWER: {answer or expected}"
            return text, dict(input=usage, cache_read=0, cache_write=0, output=1) if usage else None

        encoding = SimpleNamespace(encode_ordinary=str.split)
        output = io.StringIO()
        with (patch.object(board, "load_tokenizer", return_value=encoding), redirect_stdout(output),
              patch.object(conversation, "find", lambda name: None if name == self.missing else name)):
            self.assertEqual(benchmark.main(["--output", str(self.output), *args], ask=answer_with or ask), code,
                             output.getvalue())
        return output.getvalue()

    def test_plan_makes_no_calls(self):
        output = self.run_benchmark()
        self.assertIn("at most", output)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.output.exists())

    def test_run_requires_a_usage_limit(self):
        self.run_benchmark("--run", code=1)
        self.assertEqual(self.calls, [])

    def test_runs_every_profile_off_the_real_board(self):
        output = self.run_benchmark("--run", "--usage-limit", "100000")
        rows = json.loads(self.output.read_text())["runs"]
        self.assertEqual(len(rows), 3 * len(benchmark.TASKS))
        self.assertTrue(all(row["passed"] for row in rows))
        self.assertEqual({requested["effort"] for _, requested in self.calls}, {"low", "medium", "high"})
        self.assertEqual({address.split(" | ")[0] for address, _ in self.calls}, {"Claude", "Codex"})
        self.assertEqual(rows[0]["usage"], dict(input=20, cache_read=0, cache_write=0, output=2))
        self.assertEqual(rows[0]["reported_cost_usd"], 1.0)
        self.assertIn("economy", output)
        self.assertFalse((self.home / ".modelogue/board.sqlite3").exists())

    def test_agreement_on_a_wrong_answer_fails(self):
        self.run_benchmark("--run", "--usage-limit", "100000", "--profile", "economy", answer="nonsense")
        rows = json.loads(self.output.read_text())["runs"]
        self.assertEqual({(row["stop"], row["passed"]) for row in rows}, {("agreed", False)})

    def test_total_limit_covers_all_runs(self):
        output = self.run_benchmark("--run", "--usage-limit", "30")
        self.assertEqual(len(self.calls), 3)
        self.assertIn("Stopped early", output)
        self.assertEqual(len(json.loads(self.output.read_text())["runs"]), 2)

    def test_unknown_usage_stops_everything(self):
        self.assertIn("Stopped early", self.run_benchmark("--run", "--usage-limit", "100000", usage=0, code=1))
        self.assertEqual(len(self.calls), 1)

    def test_existing_results_are_not_overwritten(self):
        self.output.write_text("keep")
        self.run_benchmark("--run", "--usage-limit", "100000", code=1)
        self.assertEqual((self.output.read_text(), self.calls), ("keep", []))

    def test_incomplete_handoffs_stay_out_of_the_summary(self):
        output = self.run_benchmark("--run", "--usage-limit", "50")
        # Two complete handoffs, then one cut off by the limit.
        self.assertEqual([row["stop"] for row in json.loads(self.output.read_text())["runs"]],
                         ["agreed", "agreed", "usage_limit"])
        self.assertIn("1 incomplete handoff", output)
        self.assertNotIn("0/1", output)

    def test_problems_are_found_before_spending(self):
        run = ("--run", "--usage-limit", "100000")
        self.missing = "codex"
        self.run_benchmark(*run, code=1)
        self.missing = None
        self.run_benchmark(*run, "--turns", "1", code=1)
        self.run_benchmark(*run, "--output", str(self.home / "bad\0name.json"), code=1)
        (self.home / "models_cache.json").write_text(json.dumps(dict(fetched_at="today", models=[
            dict(slug="small", visibility="list", supported_reasoning_levels=[dict(effort="low")])])))
        self.settings.parent.mkdir()
        self.settings.write_text(json.dumps(dict(Codex=dict(model="small"))))
        self.run_benchmark(*run, code=1)
        self.assertEqual(self.calls, [])

    def test_profile_order_rotates(self):
        self.run_benchmark("--run", "--usage-limit", "100000")
        rows = json.loads(self.output.read_text())["runs"]
        self.assertEqual({row["profile"] for row in rows[::3]}, {"economy", "balanced", "performance"})

    def test_interrupted_handoff_is_recorded(self):
        def ask(address, task, proposal, remaining, context=None, *, turn):
            if proposal:
                raise KeyboardInterrupt
            return "ANSWER: 2", dict(input=10, cache_read=0, cache_write=0, output=1)

        output = self.run_benchmark("--run", "--usage-limit", "100000", answer_with=ask, code=1)
        row, = json.loads(self.output.read_text())["runs"]
        self.assertEqual((row["stop"], row["usage_tokens"], row["usage_complete"]), ("interrupted", 11, False))
        self.assertIn("Interrupted", output)

    def test_scoring_reads_only_the_final_answer_line(self):
        task = next(t for t in benchmark.TASKS if t.name == "blockers")
        for right in ("ANSWER: 9\nANSWER:  2 ", "ANSWER: 2.", "**ANSWER: 2**", "**ANSWER:** `2`"):
            self.assertTrue(benchmark.passed(task, right), right)
        schedule = next(t for t in benchmark.TASKS if t.name == "schedule")
        self.assertTrue(benchmark.passed(schedule, "ANSWER: 14:15\u201314:50"))
        self.assertFalse(benchmark.passed(schedule, "ANSWER: 14:15-14:5"))
        for wrong in ("ANSWER: 2\nANSWER: 9", "The answer is 2", "", None):
            self.assertFalse(benchmark.passed(task, wrong))


@unittest.skipIf(os.name == "nt", "Windows stops the tree by process ID")
class LauncherScriptTest(Disposable):
    def test_timeout_stops_the_program_behind_a_script(self):
        marker, script = self.home / "finished.txt", self.home / "claude"
        script.write_text(f"#!/bin/sh\n(sleep 3; echo done > '{marker}') &\nwait\n")
        script.chmod(0o755)
        with self.assertRaises(subprocess.TimeoutExpired):
            conversation.launch([str(script)], timeout=1)
        time.sleep(3)
        self.assertFalse(marker.exists())


@unittest.skipUnless(os.name == "nt", "Batch files only exist on Windows")
class BatchClientTest(Disposable):
    def test_discussions_start_batch_file_clients(self):
        (self.home / "stub.py").write_text('''
import json, sys
client, args, payload = sys.argv[1], sys.argv[2:], json.load(sys.stdin)
assert args[args.index("--model") + 1] == "m", args
if client == "claude":
    assert args[args.index("--tools") + 1] == "" and args[args.index("--effort") + 1] == "low", args
    print(json.dumps(dict(result=payload["task"], total_cost_usd=0.25, usage=dict(input_tokens=1, output_tokens=1,
        cache_creation_input_tokens=0, cache_read_input_tokens=0))))
else:
    assert 'model_reasoning_effort="low"' in args, args
    print(json.dumps(dict(type="item.completed", item=dict(type="agent_message", text=payload["task"]))))
    print(json.dumps(dict(type="turn.completed", usage=dict(input_tokens=1, output_tokens=1))))
''')
        for name in ("claude", "codex"):
            (self.home / f"{name}.cmd").write_text(f'@"{sys.executable}" "{self.home / "stub.py"}" {name} %*\n')
        with patch.dict(os.environ, PATH=str(self.home)):
            for address in ("Claude | a", "Codex | b"):
                turn = dict(requested=dict(model="m", effort="low"), reported_models=[])
                text, usage = conversation.ask(address, "R&D 100% <done>", None, 9, turn=turn)
                self.assertEqual((text, usage["output"]), ("R&D 100% <done>", 1))
                self.assertEqual(turn.get("reported_cost_usd"), 0.25 if "Claude" in address else None)

    def test_wake_starts_batch_files_from_path_only(self):
        here, tools = self.home / "here", self.home / "tools"
        for folder in (here, tools):
            folder.mkdir()
            (folder / "tool.cmd").write_text(f"@echo {folder.name}\n@helper\n")
            (folder / "helper.cmd").write_text(f"@echo helper {folder.name}\n")
        environment = dict(os.environ, PATH=str(tools) + os.pathsep + os.environ["PATH"])
        environment.pop("NODEFAULTCURRENTDIRECTORYINEXEPATH", None)

        def call(me, *args):
            return subprocess.run([sys.executable, SCRIPTS / "board.py", "--me", me, *args], cwd=here, env=environment,
                                  capture_output=True, encoding="utf-8")

        call("Claude | a", "send", "Codex | b", "hello")
        result = call("Codex | b", "wake", "--from", "Claude | a", "--wait", "1", "--", "tool")
        self.assertEqual((result.returncode, result.stdout.split("\n")[:2]), (0, ["tools", "helper tools"]), result.stderr)
        self.assertIn("not found", call("Codex | b", "wake", "--from", "Claude | a", "--wait", "1", "--", "nothing").stderr)

    def test_batch_clients_in_unusual_folders(self):
        folder = self.home / "Tom&Jerry(1)"
        folder.mkdir()
        (folder / "claude.cmd").write_text("@echo ok\n")
        with patch.dict(os.environ, PATH=str(folder)), tempfile.TemporaryFile() as sink:
            result = conversation.launch([conversation.find("claude"), "a b", ""], stdout=sink, timeout=20)
            sink.seek(0)
            self.assertEqual((result.returncode, sink.read().strip()), (0, b"ok"))

    def test_wake_refuses_arguments_a_batch_file_would_run(self):
        (self.home / "tool.cmd").write_text("@echo %*\n")
        result = subprocess.run([sys.executable, SCRIPTS / "board.py", "--me", "Codex | b", "wake", "--from", "Claude | a",
                                 "--wait", "1", "--", str(self.home / "tool.cmd"), "a&echo:INJECTED"],
                                capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, 2)
        self.assertIn("batch file", result.stderr)

    def test_empty_extensions_are_ignored(self):
        (self.home / "claude").write_text("#!/bin/sh")
        (self.home / "claude.cmd").write_text("")
        with patch.dict(os.environ, PATH=str(self.home), PATHEXT=".EXE;.CMD;"):
            self.assertEqual(conversation.find("claude"), str(self.home / "claude.cmd"))
        with patch.dict(os.environ, PATH=str(self.home), PATHEXT=";.CMD"):
            self.assertEqual(conversation.find("claude"), str(self.home / "claude.cmd"))

    def test_timeout_stops_the_program_behind_a_batch_file(self):
        marker = self.home / "finished.txt"
        (self.home / "slow.py").write_text(f"import time; time.sleep(4); open({str(marker)!r}, 'w')")
        (self.home / "claude.cmd").write_text(f'@"{sys.executable}" "{self.home / "slow.py"}"\n')
        with patch.dict(os.environ, PATH=str(self.home)), self.assertRaises(subprocess.TimeoutExpired):
            conversation.launch([conversation.find("claude")], timeout=1)
        time.sleep(5)
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
