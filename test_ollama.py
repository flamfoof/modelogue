# SPDX-License-Identifier: MPL-2.0
"""Local discussions against a stand-in for Ollama. No model runs."""
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "modelogue/scripts"))

import board
import conversation
import local_models
import model_settings

SMALL, CLOUD = "small:1b", "huge:cloud"
ONE, TWO = "Ollama | one", "Ollama | two"


class OllamaTest(unittest.TestCase):
    def setUp(self):
        test, self.asked, self.answers, self.pause = self, [], [], 0
        self.installed = [dict(name=SMALL, size=1), dict(name=CLOUD, remote_host="https://ollama.com", remote_model="huge")]

        class Handler(BaseHTTPRequestHandler):
            def reply(self, data, status=200):
                body = data if isinstance(data, bytes) else json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    for _ in range(test.pause):  # White space before JSON is valid, so this looks alive.
                        self.wfile.flush()
                        time.sleep(0.1)
                    self.wfile.write(body)
                except OSError:
                    pass

            def do_GET(self):
                self.reply(test.installed if isinstance(test.installed, bytes) else dict(models=test.installed))

            def do_POST(self):
                test.asked.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                answer = test.answers.pop(0)
                if isinstance(answer, str):
                    answer = dict(message=dict(content=answer), model=SMALL, done_reason="stop", prompt_eval_count=30,
                                  prompt_eval_cached_count=10, eval_count=5)
                self.reply(answer, 500 if isinstance(answer, dict) and "error" in answer else 200)

            def log_message(self, *_):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "models.json"
        # A proxy or another host must never see a local discussion.
        environment = patch.dict(os.environ, OLLAMA_HOST=f"0.0.0.0:{server.server_port}", HTTP_PROXY="http://127.0.0.1:9",
                                 http_proxy="http://127.0.0.1:9", HOME=folder.name, USERPROFILE=folder.name)
        environment.start()
        self.addCleanup(environment.stop)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def converse(self, *answers, me=ONE, peer=TWO, profiles=None, turns=4, budget=500, task="Plan"):
        self.answers[:] = answers
        args = SimpleNamespace(me=me, peer=peer, task=task, turns=turns, budget=budget, usage_limit=None, cc=[],
                               agent_budget=None, profiles=profiles or {"ollama": {"model": SMALL}})
        board.check_discussion(args)
        return conversation.converse(self.db, args, SimpleNamespace(encode_ordinary=list), board.run)

    def test_two_local_sessions_agree(self):
        report = self.converse("Use a queue.", '{"agree": true, "proposal": ""}')
        self.assertEqual((report["stop"], report["answer"], report["usage_tokens"]), ("agreed", "Use a queue.", 70))
        self.assertEqual(report["turns"][0]["usage"], dict(input=20, cache_read=10, cache_write=0, output=5))
        self.assertEqual(report["turns"][0]["reported_models"], [SMALL])
        path, request = self.asked[1]
        self.assertEqual((path, request["model"], request["stream"], request["think"]), ("/api/chat", SMALL, False, False))
        self.assertEqual([message["role"] for message in request["messages"]], ["system", "user"])
        self.assertIn("Use a queue.", request["messages"][1]["content"])
        self.assertNotIn("tools", request)
        self.assertNotIn("format", self.asked[0][1])
        self.assertIn("agree", request["format"]["required"])
        # Ollama shortens a prompt that does not fit without saying so.
        self.assertGreaterEqual(request["options"]["num_ctx"], len(request["messages"][1]["content"]))
        self.assertGreater(request["options"]["num_predict"], 0)

    def test_a_better_proposal_replaces_the_first(self):
        report = self.converse("one", '{"agree": false, "proposal": "two"}', '{"agree": true, "proposal": "x"}')
        self.assertEqual((report["stop"], report["answer"], len(report["turns"])), ("agreed", "two", 3))

    def test_the_same_proposal_again_is_agreement(self):
        # Small models often say that they disagree and then repeat the text.
        report = self.converse("Use a  queue.", '{"agree": false, "proposal": "Use a queue.\\n"}')
        self.assertEqual((report["stop"], report["answer"]), ("agreed", "Use a  queue."))

    def test_nothing_is_sent_without_a_usable_local_model(self):
        for model, problem in ((None, "Choose a local model"), (CLOUD, "is a cloud model"), ("missing", "ollama pull missing")):
            with self.subTest(model=model), self.assertRaisesRegex(ValueError, problem):
                # Claude would answer first and use the quota.
                self.converse(peer="Claude | paid", profiles={"ollama": {"model": model}})
        self.assertEqual(self.asked, [])
        self.assertFalse(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='messages'").fetchall())

    def test_a_stopped_server_is_explained(self):
        with patch.dict(os.environ, OLLAMA_HOST="127.0.0.1:9"), self.assertRaisesRegex(ValueError, "ollama serve"):
            self.converse()

    def test_a_bad_answer_stops_with_an_error(self):
        cut = dict(message=dict(content="Use a"), model=SMALL, done_reason="length", prompt_eval_count=3, eval_count=9)
        for answer, problem in ((dict(error="out of memory"), "out of memory"), (dict(message={}), "usage"), ("", "Empty"),
                                (b"[" * 200000, "Unexpected answer"), (dict(cut, message=None, done_reason="stop"), "answer")):
            with self.subTest(problem=problem):
                report = self.converse(answer)
                self.assertEqual(report["stop"], "error")
                self.assertIn(problem, report["error"])
        for verdict in ('{"agree": false, "proposal": null}', '{"agree": false}', "[]", "no", '{"agree": 1, "proposal": "x"}',
                        '{"agree": false, "proposal": "AGREE"}', "[" * 200000):
            with self.subTest(verdict=verdict[:40]):
                report = self.converse("one", verdict)
                # The tokens were used and reported, whatever the answer was.
                self.assertEqual((report["stop"], report["answer"], report["usage_tokens"], report["usage_complete"]),
                                 ("error", "one", 70, True))
        report = self.converse(cut)
        self.assertEqual((report["stop"], report["usage_tokens"], report["usage_complete"]), ("budget", 12, True))

    def test_an_unexpected_model_list_is_an_error(self):
        for listed in (["x"], [{}], [None], 5, [dict(name=[])], b"[" * 200000, b"<html>"):
            self.installed = listed
            with self.subTest(listed=str(listed)[:20]), self.assertRaises(ValueError):
                self.converse()

    def test_a_large_budget_does_not_refuse_a_short_question(self):
        report = self.converse("one", '{"agree": true, "proposal": ""}', budget=100000)
        self.assertEqual(report["stop"], "agreed")
        self.assertLessEqual(self.asked[0][1]["options"]["num_ctx"], 32768)
        self.assertIs(self.asked[0][1]["truncate"], False)

    def test_a_question_that_cannot_fit_is_refused_before_any_call(self):
        self.installed[0]["details"] = dict(context_length=2048)
        with self.assertRaisesRegex(ValueError, "too long"):
            self.converse(peer="Claude | paid", task="x" * 3000, budget=9000)
        self.assertEqual(self.converse("one", '{"agree": true, "proposal": ""}', task="x" * 900, budget=9000)["stop"], "agreed")
        self.assertEqual(self.asked[0][1]["options"]["num_ctx"], 2048)

    def test_embedding_models_are_not_offered(self):
        self.installed.append(dict(name="embed:latest", capabilities=["embedding"]))
        self.assertEqual(list(model_settings.catalog("ollama")["models"]), [SMALL])
        with self.assertRaisesRegex(ValueError, "cannot take part"):
            self.converse(peer="Claude | paid", profiles={"ollama": {"model": "embed"}})

    def test_a_slow_answer_is_stopped(self):
        self.pause = 30
        start = time.monotonic()
        with patch.object(local_models, "SECONDS", 0.5), self.assertRaisesRegex(ValueError, "too long to answer"):
            local_models.call("GET", "/api/tags")
        self.assertLess(time.monotonic() - start, 2)

    def test_the_port_of_another_computer_is_not_used(self):
        for host, port in (("", 11434), ("192.168.1.5:8080", 11434), ("http://other:8080", 11434), ("0.0.0.0:99", 99),
                           (":99", 99), ("http://localhost:99/", 99), ("127.0.0.1", 11434), ("[::1]:99", 99)):
            with self.subTest(host=host), patch.dict(os.environ, OLLAMA_HOST=host):
                self.assertEqual(local_models.port(), port)

    def test_a_name_without_a_tag_means_latest(self):
        self.installed.append(dict(name="other:latest"))
        self.assertEqual(model_settings.initialize(self.path, "Ollama", "other", None)["model"], "other:latest")

    def test_settings_list_only_local_models(self):
        shown = model_settings.describe(self.path, "Ollama", True)
        self.assertEqual((list(shown["models"]), shown["profile"], shown["effort"]), ([SMALL], "local", None))
        # With one model there is nothing to choose.
        self.assertEqual(model_settings.initialize(self.path, "Ollama", "current", None)["model"], SMALL)
        self.assertEqual(model_settings.resolve(model_settings.load(self.path), TWO)["model"], SMALL)
        for selection, effort in ((CLOUD, None), (SMALL, "low")):
            with self.assertRaises(ValueError):
                model_settings.choose(self.path, "Ollama | x", selection, effort)

    def test_other_addresses_are_still_refused(self):
        with self.assertRaisesRegex(ValueError, "Ollama"):
            self.converse(peer="Gemini | x")


if __name__ == "__main__":
    unittest.main()
