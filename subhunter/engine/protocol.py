"""JSON-RPC 2.0 over newline-delimited JSON (one message per line, UTF-8).

The peer reads requests on one thread and dispatches them to handlers; writes
are serialized with a lock so notifications from worker threads never
interleave with responses.
"""
import json
import threading
import traceback

from ..core.logger import log

# JSON-RPC 2.0 reserved codes
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
# Application codes (documented in PROTOCOL.md)
NOT_INITIALIZED = -32002
UNSUPPORTED_VERSION = -32003
NOT_FOUND = -32004
FAILED = -32005


class RpcError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class Reply:
    """A result plus work to start only after the response is sent, so the
    client knows an id (e.g. searchId) before notifications about it arrive."""

    def __init__(self, result, then):
        self.result = result
        self.then = then


class Peer:
    def __init__(self, reader, writer):
        self._reader = reader
        self._writer = writer
        self._lock = threading.Lock()
        self._handlers = {}

    def on(self, method, handler, blocking=False):
        """handler(params: dict) -> result (JSON-serializable) or raises RpcError.
        blocking=True runs it on its own thread so slow work (downloads) does
        not hold up the requests that follow, such as cancel."""
        self._handlers[method] = (handler, blocking)

    def notify(self, method, params):
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def serve(self, should_stop=lambda: False):
        """Read and dispatch until EOF or should_stop() after a message."""
        for line in self._reader:
            line = line.strip()
            if line:
                self._handle_line(line)
            if should_stop():
                break

    def _send(self, message):
        data = json.dumps(message, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            self._writer.write(data + "\n")
            self._writer.flush()

    def _error(self, msg_id, code, message, data=None):
        error = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        self._send({"jsonrpc": "2.0", "id": msg_id, "error": error})

    def _handle_line(self, line):
        try:
            msg = json.loads(line)
        except ValueError as e:
            self._error(None, PARSE_ERROR, f"parse error: {e}")
            return
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            self._error(msg.get("id") if isinstance(msg, dict) else None, INVALID_REQUEST, "invalid request")
            return

        msg_id = msg.get("id")
        is_notification = "id" not in msg
        params = msg.get("params", {})
        if not isinstance(params, dict):
            if not is_notification:
                self._error(msg_id, INVALID_PARAMS, "params must be an object")
            return

        entry = self._handlers.get(msg["method"])
        if entry is None:
            if not is_notification:
                self._error(msg_id, METHOD_NOT_FOUND, f"unknown method {msg['method']}")
            return
        handler, blocking = entry
        if blocking:
            threading.Thread(target=self._call, args=(handler, msg, params, msg_id, is_notification),
                             daemon=True).start()
        else:
            self._call(handler, msg, params, msg_id, is_notification)

    def _call(self, handler, msg, params, msg_id, is_notification):
        try:
            result = handler(params)
        except RpcError as e:
            if not is_notification:
                self._error(msg_id, e.code, e.message, e.data)
            return
        except Exception as e:
            log.error(f"engine: {msg['method']} failed: {e}\n{traceback.format_exc()}")
            if not is_notification:
                self._error(msg_id, INTERNAL_ERROR, str(e) or type(e).__name__)
            return
        then = None
        if isinstance(result, Reply):
            result, then = result.result, result.then
        if not is_notification:
            self._send({"jsonrpc": "2.0", "id": msg_id, "result": result})
        if then is not None:
            then()
