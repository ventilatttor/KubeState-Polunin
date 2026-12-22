"""Одно состояние на ординаль. Запись через атомарную замену файла."""
import hashlib
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STATE = Path(os.getenv("DATA_DIR", "/data")) / "state"
LOCK = threading.Lock()
BUSY = threading.BoundedSemaphore(2)


def state(value=None):
    with LOCK:
        if value is not None:
            # Читатель не должен увидеть частичную запись при одновременной проверке Ready.
            tmp = STATE.with_suffix(".tmp")
            with tmp.open("wb") as stream:
                stream.write(value.encode())
                stream.flush()
                os.fsync(stream.fileno())
            tmp.replace(STATE)
        raw = STATE.read_bytes() if STATE.exists() else b""
    return dict(pod=os.environ["POD_NAME"], node=os.environ["NODE_NAME"],
                value=raw.decode(), sha256=hashlib.sha256(raw).hexdigest())


class Handler(BaseHTTPRequestHandler):
    timeout = 4

    def log_request(self, *args):
        pass  # Не заполнять журнал запросами генератора.

    def reply(self, body, status=200):
        raw = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/data":
            self.access()
        elif self.path == "/burn":
            if not BUSY.acquire(False):
                return self.reply({}, 429)
            try:
                end = time.monotonic() + 0.15
                while time.monotonic() < end:
                    sum(i*i for i in range(5000))
            finally:
                BUSY.release()
            self.reply({"ok": True})
        else:
            self.reply({}, 404)

    def do_POST(self):
        if self.path != "/data":
            return self.reply({}, 404)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 16384:
                return self.reply({}, 413)
            value = json.loads(self.rfile.read(size))["value"]
            if not isinstance(value, str) or len(value) > 1024:
                return self.reply({}, 422)
            value.encode()
        except (ValueError, KeyError, TypeError):
            return self.reply({}, 400)
        self.access(value)

    def access(self, value=None):
        try:
            self.reply(state(value))
        except (OSError, UnicodeError):
            self.reply({"error": "storage"}, 500)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
