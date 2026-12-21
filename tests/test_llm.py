import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from coach import llm

GB = 1 << 30
REFUSED = llm.urllib.error.URLError(ConnectionRefusedError())


class FakeOllama(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.models = ["qwen3:8b", "qwen2.5:7b"]
        self.loaded = {}
        self.requests = []
        self.answer = ["Ward ", "the river."]
        self.done_reason = "stop"
        self.ignore_num_gpu = False
        self.broken = set()
        self.delay = 0


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, obj, code=200):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(obj).encode())

    def do_GET(self):
        s = self.server
        if self.path == "/api/tags":
            self.reply({"models": [{"name": m} for m in s.models]})
        elif self.path == "/api/ps":
            self.reply({"models": [{"name": m, "size_vram": v} for m, v in s.loaded.items()]})
        else:
            self.reply({"version": "test"})

    def do_POST(self):
        s = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        s.requests.append((self.path, body))
        model = body["model"]
        if body.get("keep_alive") == 0:
            s.loaded.pop(model, None)
            return self.reply({"done": True})
        if model in s.broken:
            return self.reply({"error": "cannot load"}, 500)
        cpu = body["options"].get("num_gpu") == 0 and not s.ignore_num_gpu
        s.loaded.setdefault(model, 0 if cpu else 6 * GB)  # a loaded model stays where it is
        if self.path == "/api/generate":
            return self.reply({"done": True})
        self.send_response(200)
        self.end_headers()
        try:
            for part in s.answer:
                time.sleep(s.delay)
                self.wfile.write(json.dumps({"message": {"content": part}}).encode() + b"\n")
                self.wfile.flush()
            self.wfile.write(json.dumps(
                {"message": {"content": ""}, "done": True, "done_reason": s.done_reason}).encode())
        except OSError:
            pass


class LlmTest(unittest.TestCase):
    def setUp(self):
        self.server = FakeOllama()
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        patch = mock.patch.object(llm, "BASE_URL", f"http://127.0.0.1:{self.server.server_port}")
        patch.start()
        self.addCleanup(patch.stop)

    def chats(self):
        return [b for p, b in self.server.requests if p == "/api/chat"]

    def test_available(self):
        self.assertEqual(llm.available(), (True, "qwen3:8b"))
        self.server.models = ["qwen2.5:7b"]
        self.assertEqual(llm.available(), (True, "qwen2.5:7b"))
        self.server.models = ["other"]
        self.assertFalse(llm.available()[0])

    def test_gpu_request(self):
        self.assertEqual(llm.generate("hi", system="be brief"), "Ward the river.")
        body = self.chats()[0]
        self.assertIs(body["think"], False)
        self.assertNotIn("num_gpu", body["options"])
        self.assertEqual([m["role"] for m in body["messages"]], ["system", "user"])

    def test_in_game_request(self):
        self.assertEqual(llm.generate("hi", in_game=True), "Ward the river.")
        options = self.chats()[0]["options"]
        self.assertEqual((options["num_gpu"], options["num_thread"], options["num_ctx"]),
                         (0, 4, 2048))
        self.assertEqual(self.server.loaded, {"qwen3:8b": 0})

    def test_in_game_clears_gpu_first(self):
        self.server.loaded = {"qwen3:8b": 6 * GB, "qwen2.5:7b": 5 * GB}
        self.assertTrue(llm.generate("hi", in_game=True))
        self.assertEqual(self.server.loaded, {"qwen3:8b": 0})

    def test_gpu_mode_clears_cpu_copy(self):
        self.server.loaded = {"qwen3:8b": 0}
        self.assertTrue(llm.generate("hi"))
        self.assertEqual(self.server.loaded, {"qwen3:8b": 6 * GB})

    def test_in_game_refuses_to_hold_vram(self):
        self.server.ignore_num_gpu = True
        self.assertIsNone(llm.generate("hi", in_game=True))
        self.assertEqual(self.chats(), [])
        self.assertEqual(self.server.loaded, {})
        self.assertIn("graphics card", llm.last_error)

    def test_falls_back_to_second_model(self):
        self.server.broken = {"qwen3:8b"}
        self.assertEqual(llm.generate("hi"), "Ward the river.")
        self.assertNotIn("think", self.chats()[-1])
        self.server.broken = set(llm.MODELS)
        self.assertIsNone(llm.generate("hi"))
        self.assertIn("cannot load", llm.last_error)

    def test_thinking_is_removed(self):
        for raw, want in (("<think>a\nb</think>\n\nGo.", "Go."), ("a</think>Go.", "Go."),
                          ("Go.<think>unfinished", "Go."), ("Go.", "Go.")):
            self.server.answer = [raw]
            self.assertEqual(llm.generate("hi"), want)
        self.server.answer = ["<think>only"]
        self.assertIsNone(llm.generate("hi"))

    def test_token_limit_ends_on_a_sentence(self):
        self.server.answer = ["You had 7.5 CS. Next time you"]
        self.server.done_reason = "length"
        self.assertEqual(llm.generate("hi"), "You had 7.5 CS.")

    def test_long_prompts(self):
        self.assertTrue(llm.generate("x" * 12000))
        self.assertEqual(self.chats()[-1]["options"]["num_ctx"], 8192)
        self.assertIsNone(llm.generate("x" * 12000, in_game=True))
        self.assertIn("too long", llm.last_error)

    def test_timeout_covers_the_whole_answer(self):
        self.server.answer, self.server.delay = ["a "] * 50, 0.1
        start = time.monotonic()
        self.assertIsNone(llm.generate("hi", timeout=0.5))
        self.assertLess(time.monotonic() - start, 1.5)

    def test_unload_stops_a_running_generation(self):
        self.server.answer, self.server.delay = ["a "] * 100, 0.05
        results = []
        t = threading.Thread(target=lambda: results.append(llm.generate("hi")))
        t.start()
        while not self.server.loaded:
            time.sleep(0.01)
        self.assertTrue(llm.unload())
        t.join(3)
        self.assertEqual(results, [None])
        self.assertEqual(self.server.loaded, {})

    def test_bad_arguments_do_not_raise(self):
        self.assertIsNone(llm.generate(None))


class NoServerTest(unittest.TestCase):
    @mock.patch.object(llm, "_call", side_effect=REFUSED)
    def test_clear_reason(self, _):
        ok, reason = llm.available()
        self.assertFalse(ok)
        self.assertIn("not running", reason)
        self.assertIsNone(llm.generate("hi"))
        self.assertTrue(llm.unload())

    @mock.patch.object(llm, "_call", side_effect=REFUSED)
    @mock.patch.object(llm.shutil, "which", return_value=None)
    @mock.patch.object(llm.os.path, "isfile", return_value=False)
    def test_ensure_server_without_ollama(self, *_):
        ok, reason = llm.ensure_server()
        self.assertFalse(ok)
        self.assertIn("not found", reason)

    @mock.patch.object(llm.subprocess, "Popen")
    @mock.patch.object(llm.shutil, "which", return_value=__file__)
    def test_ensure_server_starts_hidden(self, _, popen):
        popen.return_value.poll.return_value = None
        answers = [REFUSED, {"version": "x"}, {"models": [{"name": "qwen3:8b"}]}]
        with mock.patch.object(llm, "_server", None), \
                mock.patch.object(llm, "_call", side_effect=answers):
            self.assertEqual(llm.ensure_server(), (True, "qwen3:8b"))
        self.assertTrue(popen.call_args.kwargs["creationflags"] & llm.subprocess.CREATE_NO_WINDOW)


if __name__ == "__main__":
    unittest.main()
