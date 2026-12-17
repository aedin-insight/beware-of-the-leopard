"""Offline tests for ask: every in-process request hits a stub, never the network."""
import io
import json
import os
import runpy
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError

ASK = str(Path(__file__).with_name("ask"))
KEY = "dummy-key-for-tests"
DONE = b"data: [DONE]\n\n"


def sse(text, **extra):
    return b"data: " + json.dumps({"choices": [{"delta": {"content": text}, **extra}]}).encode() + b"\n\n"


def run(*argv, reply=sse("ok") + DONE, stdin=b"", encoding="utf-8"):
    """Run ask as __main__; return (status, stdout, stderr, build_opener mock)."""
    out, err = io.TextIOWrapper(io.BytesIO(), encoding, newline=""), io.StringIO()
    result = reply if isinstance(reply, Exception) else io.BytesIO(reply)
    build = mock.Mock(**{"return_value.open.side_effect": [result]})
    with mock.patch("urllib.request.build_opener", build), mock.patch.dict(os.environ, OPENROUTER_API_KEY=KEY), \
            mock.patch.multiple(sys, argv=["ask", *argv], stdout=out, stderr=err,
                                stdin=io.TextIOWrapper(io.BytesIO(stdin), encoding)):
        try:
            code = runpy.run_path(ASK, run_name="__main__") and 0
        except SystemExit as exc:
            code = exc.code
    if isinstance(code, str):  # sys.exit(message) prints to stderr and exits 1
        code = err.write(code) and 1
    out.flush()
    return code, out.buffer.getvalue().decode("utf-8"), err.getvalue(), build


class AskTest(unittest.TestCase):
    def test_request_construction(self):
        for argv, stdin in ((["--model", "x/y:free", "héllo"], b""), (["--model", "x/y:free"], "héllo".encode())):
            code, out, _, build = run(*argv, stdin=stdin)
            self.assertEqual((code, out), (0, "ok"))
            (request,), timeout = build.return_value.open.call_args
            self.assertEqual((request.get_method(), request.full_url, timeout, request.get_header("Authorization")),
                             ("POST", "https://openrouter.ai/api/v1/chat/completions", {"timeout": 45}, "Bearer " + KEY))
            self.assertEqual(json.loads(request.data), {"model": "x/y:free", "stream": True,
                             "messages": [{"role": "user", "content": "héllo"}]})
            self.assertIsNone(build.call_args.args[0]().redirect_request(request, None, 302, "", {}, "http://x"))
        self.assertRegex(run("hi")[3].return_value.open.call_args.args[0].data, rb'"model": "[^"]+:free"')

    def test_each_chunk_is_flushed_before_the_next_is_read(self):
        log = []
        out = mock.Mock(write=log.append, flush=lambda: log.append("flush"))
        lines = (line for c in "ab" for line in (log.append("read") or sse(c)).splitlines(True))
        runpy.run_path(ASK)["stream"]((line for part in (lines, DONE.splitlines(True)) for line in part), out)
        self.assertEqual(log, ["read", "a", "flush", "read", "b", "flush"])

    def test_failures_are_nonzero_and_redacted(self):
        secret = f"{KEY} private-prompt"
        http = [HTTPError("https://x", c, secret, {}, io.BytesIO(secret.encode())) for c in (302, 401, 404, 429, 500)]
        for reply in (*http, URLError(secret), TimeoutError(secret), ValueError(secret),
                      b'data: {"error": {"message": "%s"}}\n\n' % secret.encode(), b"data: %s\n\n" % secret.encode()):
            code, out, err, _ = run("private-prompt", reply=reply)
            self.assertEqual((code, out), (1, ""), reply)
            self.assertRegex(err, r"^ask: [^\n]+$")
            self.assertNotRegex(err, f"{KEY}|private-prompt|Traceback")

    def test_truncated_or_empty_stream_fails_but_keeps_partial_text(self):
        for reply, partial in ((sse("part"), "part"), (sse("part") + b'data: {"cho', "part"), (b"", ""), (DONE, ""),
                               (sse("part") + sse("", finish_reason="length") + DONE, "part")):
            self.assertEqual(run("hi", reply=reply)[:2], (1, partial), reply)

    def test_comments_crlf_and_terminal_controls(self):
        reply = b": OPENROUTER PROCESSING\r\n\r\n" + (sse("\x1b]0;x\x07é\n") + DONE).replace(b"\n", b"\r\n")
        self.assertEqual(run("hi", reply=reply)[:2], (0, "]0;xé\n"))

    def test_real_cli(self):
        env = {k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"}  # no key: exits before any request
        for argv, code, text in ((["--help"], 0, "--model"), (["hi"], 2, "OPENROUTER_API_KEY"), ([], 2, "must contain"),
                                 ([" "], 2, "must contain"), (["two", "words"], 2, "unrecognized")):
            done = subprocess.run([sys.executable, ASK, *argv], input="", env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(done.returncode, code, argv)
            self.assertIn(text, done.stderr if code else done.stdout)

    def test_text_in_final_length_chunk_is_kept(self):
        self.assertEqual(run("hi", reply=sse("a") + sse("b", finish_reason="length") + DONE)[:2], (1, "ab"))

    def test_utf8_output_survives_windows_pipe_encoding(self):
        self.assertEqual(run("hi", reply=sse("你好") + DONE, encoding="cp1252")[:2], (0, "你好"))

    def test_utf8_stdin_survives_windows_pipe_encoding(self):
        request = run(stdin="é".encode(), encoding="cp1252")[3].return_value.open.call_args.args[0]
        self.assertEqual(json.loads(request.data)["messages"][0]["content"], "é")
