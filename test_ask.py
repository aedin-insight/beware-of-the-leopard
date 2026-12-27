"""Run `ask` as a real process against a fake OpenRouter. No key or network needed.

    python -m unittest -v
"""

import json
import os
import pathlib
import subprocess
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ASK = str(pathlib.Path(__file__).with_name("ask"))
KEY = "test-key-do-not-print"
# Runs the script with its URL and timeout replaced, so `ask` needs no test-only options.
RUNNER = """
import sys
path, url, timeout = sys.argv[1:4]
sys.argv = ["ask"] + sys.argv[4:]
scope = {"__name__": "ask"}
exec(compile(open(path, encoding="utf-8").read(), path, "exec"), scope)
scope["URL"], scope["IDLE_TIMEOUT"] = url, float(timeout)
sys.exit(scope["main"]())
"""


def chunk(text=None, finish=None, **extra):
    event = {"choices": [{"delta": {"content": text}, "finish_reason": finish}], **extra}
    return f"data: {json.dumps(event)}\n\n"


DONE = "data: [DONE]\n\n"


class FakeOpenRouter(BaseHTTPRequestHandler):
    def do_POST(self):
        self.server.body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.auth = self.headers["Authorization"]
        self.send_response(self.server.status)
        self.end_headers()
        try:
            for part in self.server.parts:
                if isinstance(part, (int, float)):
                    time.sleep(part)
                else:
                    self.wfile.write(part.encode())
                    self.wfile.flush()
        except OSError:
            pass  # The client hung up, which some tests expect.

    def log_message(self, *args):
        pass


class AskTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeOpenRouter)
        self.server.status, self.server.parts, self.server.body = 200, [], None
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def command(self, *args, timeout=10):
        url = f"http://127.0.0.1:{self.server.server_port}/"
        return [sys.executable, "-c", RUNNER, ASK, url, str(timeout), *args]

    def env(self, key=KEY):
        return {**os.environ, "OPENROUTER_API_KEY": key, "NO_PROXY": "127.0.0.1"}

    def ask(self, *args, parts=(), status=200, stdin=b"", key=KEY, timeout=10):
        self.server.parts, self.server.status = parts, status
        done = subprocess.run(
            self.command(*args, timeout=timeout),
            input=stdin, capture_output=True, env=self.env(key), timeout=30,
        )
        out = done.stdout.decode("utf-8").replace("\r\n", "\n")
        err = done.stderr.decode("utf-8", "replace")
        self.assertNotIn("Traceback", err)
        self.assertNotIn(KEY, out + err)
        return done.returncode, out, err

    def test_prompt_argument(self):
        result = self.ask("hi", parts=[chunk("Hel"), chunk("lo ✓"), chunk(finish="stop"), DONE])
        self.assertEqual(result, (0, "Hello ✓\n", ""))
        self.assertEqual(self.server.body["messages"][0]["content"], "hi")
        self.assertTrue(self.server.body["model"].endswith(":free"))
        self.assertEqual(self.server.auth, f"Bearer {KEY}")

    def test_stdin_and_model_flag(self):
        code, _, _ = self.ask("--model", "a/b:free", stdin="héllo".encode(), parts=[chunk("x"), DONE])
        self.assertEqual(code, 0)
        self.assertEqual(self.server.body["messages"][0]["content"], "héllo")
        self.assertEqual(self.server.body["model"], "a/b:free")

    def test_text_is_printed_before_the_reply_ends(self):
        self.server.parts = [chunk("first"), 3, chunk("second"), DONE]
        with subprocess.Popen(self.command("hi"), stdout=subprocess.PIPE, env=self.env()) as proc:
            self.assertEqual(proc.stdout.read(5), b"first")
            self.assertIsNone(proc.poll())
            self.assertEqual(proc.stdout.read().strip(), b"second")

    def test_no_prompt_is_a_usage_error(self):
        for args in ([], [""], ["  "]):
            code, out, err = self.ask(*args)
            self.assertEqual((code, out), (2, ""))
            self.assertIn("usage:", err)

    def test_missing_key_says_where_to_get_one(self):
        code, _, err = self.ask("hi", key="")
        self.assertEqual(code, 1)
        self.assertIn("https://openrouter.ai/keys", err)

    def test_malformed_key_is_not_printed(self):
        code, _, err = self.ask("hi", key="secret\nvalue")
        self.assertEqual(code, 1)
        self.assertNotIn("secret", err)

    def test_http_errors(self):
        body = json.dumps({"error": {"message": "upstream says no"}})
        for status, hint in ((401, "OPENROUTER_API_KEY"), (429, "--model"), (500, "500")):
            code, out, err = self.ask("hi", status=status, parts=[body])
            self.assertEqual((code, out), (1, ""))
            self.assertIn("upstream says no", err)
            self.assertIn(hint, err)

    def test_error_inside_a_200_stream(self):
        error = chunk("", "error", error={"code": 502, "message": "provider died"})
        code, out, err = self.ask("hi", parts=[chunk("partial"), error, DONE])
        self.assertEqual((code, out), (1, "partial\n"))
        self.assertIn("provider died", err)

    def test_incomplete_replies_fail(self):
        cases = {
            "connection closed": [chunk("partial")],
            "token limit": [chunk("partial", "length"), DONE],
            "no text": [chunk(finish="stop"), DONE],
            "could not read": ["data: {broken\n\n"],
        }
        for message, parts in cases.items():
            code, _, err = self.ask("hi", parts=parts)
            self.assertEqual(code, 1)
            self.assertIn(message, err)

    def test_stalled_stream_times_out(self):
        for parts in ([chunk("partial"), 4], [": keep-alive\n\n", 0.4] * 10):
            code, _, err = self.ask("hi", parts=parts, timeout=1)
            self.assertEqual(code, 1)
            self.assertIn("no data", err)

    def test_debug_prints_the_traceback_without_the_key(self):
        self.server.status, self.server.parts = 401, ["{}"]
        done = subprocess.run(self.command("--debug", "hi"), capture_output=True, env=self.env())
        self.assertEqual((done.returncode, done.stdout), (1, b""))
        self.assertIn(b"Traceback", done.stderr)
        self.assertIn(b"HTTPError", done.stderr)
        self.assertNotIn(KEY.encode(), done.stderr)

    def test_closed_pipe_is_quiet(self):
        self.server.parts = [chunk("first"), 1, chunk("second"), 0.2, chunk("third"), DONE]
        proc = subprocess.Popen(
            self.command("hi"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env()
        )
        proc.stdout.read(5)
        proc.stdout.close()
        self.assertEqual(proc.stderr.read(), b"")
        proc.stderr.close()
        self.assertEqual(proc.wait(10), 1)


if __name__ == "__main__":
    unittest.main()
