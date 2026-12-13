"""Temporary App Lab transport for the existing supervised gripper test.

Expose app.yaml port 8099 only on the trusted local network. A fresh token is
printed for each process; every stage needs its own authenticated POST.
"""

import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import secrets
import signal
import time

from commission_gripper import run_test


class StageServer(HTTPServer):
    allow_reuse_address = True

    def __init__(self, address, seconds=120, keepalive=None):
        super().__init__(address, StageHandler)
        self.timeout = 0.25
        self.token = secrets.token_urlsafe(32)
        self.deadline = time.monotonic() + seconds
        self.expected = None
        self.accepted = False
        self.step = 0
        self.keepalive = keepalive
        self.last_keepalive = None

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(1)
        return connection, address

    def confirm(self, prompt):
        stages = ("PREPARE", "OPEN", "EXERCISE")
        if self.step >= len(stages):
            raise RuntimeError("This commissioning session is already consumed.")
        stage = stages[self.step]
        if not prompt.endswith(f"Type {stage}: ") and not (
                stage == "EXERCISE" and "Type EXERCISE " in prompt):
            raise RuntimeError("Unexpected commissioning prompt; no command accepted.")
        self.expected, self.accepted = stage, False
        print(f"WAITING FOR {stage}: {prompt}", flush=True)
        while not self.accepted:
            now = time.monotonic()
            if now >= self.deadline:
                self.expected = None
                raise TimeoutError("Commissioning confirmation expired; servo rail will be disabled.")
            if (self.step > 0 and self.keepalive is not None
                    and (self.last_keepalive is None or now - self.last_keepalive >= 2)):
                if self.keepalive() is not True:
                    raise RuntimeError("Commissioning heartbeat refused; sequence stopped.")
                self.last_keepalive = time.monotonic()
            self.handle_request()
        self.expected = None
        self.step += 1
        return stage


class StageHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass  # Never copy the session token or request data into access logs.

    def reply(self, status, message):
        body = json.dumps(message).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        supplied = self.headers.get("Authorization", "").encode()
        expected = f"Bearer {self.server.token}".encode()
        if not hmac.compare_digest(supplied, expected):
            self.reply(403, {"error": "Invalid session token"})
            return False
        if time.monotonic() >= self.server.deadline:
            self.reply(410, {"error": "Session expired"})
            return False
        return True

    def do_GET(self):
        if not self.authorized():
            return
        if self.path != "/status":
            self.reply(404, {"error": "Unknown endpoint"})
            return
        self.reply(200, {"waiting_for": self.server.expected})

    def do_POST(self):
        if not self.authorized():
            return
        if self.path != "/stage":
            self.reply(404, {"error": "Unknown endpoint"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get("Transfer-Encoding") or not 1 <= length <= 8:
                raise ValueError()
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError()
            stage = body.decode("ascii")
        except (ValueError, UnicodeError):
            self.reply(400, {"error": "Expected one exact stage name"})
            return
        if time.monotonic() >= self.server.deadline:
            self.reply(410, {"error": "Session expired"})
            return
        if (self.server.accepted or stage != self.server.expected
                or stage not in ("PREPARE", "OPEN", "EXERCISE")):
            self.reply(409, {"error": "Stage is unavailable, out of order, or already consumed"})
            return
        # Consume before replying: a disconnected client must never cause a retry.
        self.server.accepted = True
        self.reply(202, {"accepted": stage, "note": "Observe App Lab logs for the command result; do not retry."})


def main(test=run_test, heartbeat=None, seconds=120):
    from arduino.router_bridge import Bridge, DEFAULT_ADDRESS

    signal.signal(signal.SIGTERM, lambda *_: signal.raise_signal(signal.SIGINT))
    bridge = Bridge(os.getenv("APP_SOCKET", DEFAULT_ADDRESS))
    try:
        if not bridge.connect(timeout=5):
            raise RuntimeError("Cannot reach arduino-router.")
        keepalive = (lambda: bridge.call(heartbeat, timeout=2)) if heartbeat else None
        with StageServer(("0.0.0.0", 8099), seconds=seconds, keepalive=keepalive) as server:
            print(f"COMMISSION TOKEN: {server.token}", flush=True)
            print(f"Port 8099; session expires in {seconds} seconds. POST exact stage text to /stage "
                  "with Authorization: Bearer <token>. No movement starts automatically.", flush=True)
            test(bridge, confirm=server.confirm)
        return 0
    except (Exception, KeyboardInterrupt) as error:
        print(f"COMMISSIONING STOPPED: {error}", flush=True)
        return 78
    finally:
        bridge.disconnect()


if __name__ == "__main__":
    raise SystemExit(main())
