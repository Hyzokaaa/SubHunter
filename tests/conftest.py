import json
import os
import queue
import subprocess
import sys
import threading
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class EngineProcess:
    """The engine as a real child process, spoken to over the protocol."""

    def __init__(self, command, fake=True):
        env = dict(os.environ)
        env.pop("SUBHUNTER_ENGINE_FAKE", None)
        if fake:
            env["SUBHUNTER_ENGINE_FAKE"] = "1"
        self.proc = subprocess.Popen(command, cwd=ROOT, env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self._next_id = 0
        self._responses = {}
        self._cond = threading.Condition()
        self.notifications = queue.Queue()
        self.raw_lines = []
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._drain_stderr, daemon=True).start()

    def _read(self):
        for raw in self.proc.stdout:
            line = raw.decode("utf-8")
            self.raw_lines.append(line)
            msg = json.loads(line)  # every stdout line must be JSON
            if "id" in msg and "method" not in msg:
                with self._cond:
                    self._responses[msg["id"]] = msg
                    self._cond.notify_all()
            else:
                self.notifications.put(msg)

    def _drain_stderr(self):
        for _ in self.proc.stderr:
            pass

    def send_raw(self, text):
        self.proc.stdin.write(text.encode("utf-8") + b"\n")
        self.proc.stdin.flush()

    def call(self, method, params=None, timeout=20):
        """Returns the whole response message (result or error)."""
        self._next_id += 1
        msg_id = self._next_id
        msg = {"jsonrpc": "2.0", "id": msg_id, "method": method}
        if params is not None:
            msg["params"] = params
        self.send_raw(json.dumps(msg))
        deadline = time.monotonic() + timeout
        with self._cond:
            while msg_id not in self._responses:
                remaining = deadline - time.monotonic()
                assert remaining > 0, f"no response to {method}"
                self._cond.wait(remaining)
            return self._responses.pop(msg_id)

    def wait_response(self, msg_id, timeout=20):
        deadline = time.monotonic() + timeout
        with self._cond:
            while msg_id not in self._responses:
                remaining = deadline - time.monotonic()
                assert remaining > 0, f"no response with id {msg_id}"
                self._cond.wait(remaining)
            return self._responses.pop(msg_id)

    def result(self, method, params=None, timeout=20):
        response = self.call(method, params, timeout)
        assert "result" in response, response
        return response["result"]

    def wait_for(self, method, predicate=lambda p: True, timeout=20):
        """Next notification `method` whose params satisfy predicate; others are kept in `seen`."""
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            assert remaining > 0, f"no {method} notification"
            msg = self.notifications.get(timeout=remaining)
            self.seen.append(msg)
            if msg["method"] == method and predicate(msg["params"]):
                return msg["params"]

    seen = None

    def close(self):
        if self.proc.poll() is None:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def engine_command():
    """SUBHUNTER_ENGINE_EXE runs the suite against a packaged engine."""
    exe = os.environ.get("SUBHUNTER_ENGINE_EXE")
    return [exe] if exe else [sys.executable, "-m", "subhunter.engine"]


@pytest.fixture
def engine():
    e = EngineProcess(engine_command())
    e.seen = []
    yield e
    e.close()


@pytest.fixture
def ready(engine):
    engine.result("initialize", {"protocolVersion": 1, "client": "tests", "languages": ["spa"]})
    return engine
