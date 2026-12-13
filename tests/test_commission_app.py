"""Loopback-only commissioning transport tests; no camera or robot accessed."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import http.client
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
import commission_app
import commission_gripper


class CommissionAppTests(unittest.TestCase):
    def test_main_session_override_extends_confirmations_but_still_expires(self):
        server_type = commission_app.StageServer
        for seconds in (120, 300):
            clock = [10.0]
            bridge = Mock()
            bridge.connect.return_value = True
            output = io.StringIO()
            def create_server(_address, **kwargs):
                server = server_type(("127.0.0.1", 0), **kwargs)
                server.handle_request = lambda: setattr(server, "accepted", True)
                return server
            def test(_bridge, confirm):
                clock[0] = 131.0
                confirm("Type PREPARE: ")
                self.assertEqual(seconds, 300)  # Default session must already have expired.
                clock[0] = 310.0
                with self.assertRaises(TimeoutError):
                    confirm("Type OPEN: ")
            module = SimpleNamespace(Bridge=lambda *_: bridge, DEFAULT_ADDRESS="unused")
            with self.subTest(seconds=seconds), patch.dict(sys.modules, {"arduino.router_bridge": module}), \
                    patch.object(commission_app, "StageServer", side_effect=create_server), \
                    patch.object(commission_app.time, "monotonic", side_effect=lambda: clock[0]), \
                    patch.object(commission_app.signal, "signal"), redirect_stdout(output):
                result = commission_app.main(test) if seconds == 120 else commission_app.main(test, seconds=300)
            self.assertEqual(result, 78 if seconds == 120 else 0)
            self.assertIn(f"expires in {seconds} seconds", output.getvalue())
            bridge.disconnect.assert_called_once()

    def request(self, server, method, path, body=None, token=None):
        client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        try:
            client.request(method, path, body, {
                "Authorization": f"Bearer {server.token if token is None else token}"})
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    def test_exact_stages_need_token_and_cannot_repeat_or_skip(self):
        calls = []
        def call(name, **kwargs):
            calls.append(name)
            return 7 if name == "commission_modules" else True
        bridge = SimpleNamespace(call=call)
        with commission_app.StageServer(("127.0.0.1", 0), seconds=5) as server, \
                ThreadPoolExecutor(max_workers=1) as worker, patch.object(
                    commission_gripper.subprocess, "run", return_value=SimpleNamespace(returncode=0)):
            result = worker.submit(commission_gripper.run_test, bridge, confirm=server.confirm)
            self.assertEqual(self.request(server, "GET", "/status")[1], {"waiting_for": "PREPARE"})
            self.assertEqual(self.request(server, "POST", "/stage", "PREPARE", token="wrong")[0], 403)
            self.assertEqual(self.request(server, "POST", "/stage", "EXERCISE")[0], 409)
            self.assertEqual(self.request(server, "POST", "/stage", "PREPARE\n")[0], 409)
            self.assertEqual(self.request(server, "POST", "/stage", "PREPARE")[0], 202)
            self.assertEqual(self.request(server, "GET", "/status")[1], {"waiting_for": "OPEN"})
            self.assertEqual(self.request(server, "POST", "/stage", "PREPARE")[0], 409)
            self.assertEqual(self.request(server, "POST", "/stage", "OPEN")[0], 202)
            self.assertEqual(self.request(server, "POST", "/stage", "OPEN")[0], 409)
            self.assertEqual(self.request(server, "POST", "/other", "EXERCISE")[0], 404)
            self.assertEqual(self.request(server, "POST", "/stage", "EXERCISE")[0], 202)
            result.result(timeout=3)
        self.assertEqual(calls, ["commission_modules", "commission_enabled", "commission_prepare",
                                 "commission_open", "commission_exercise", "commission_stop"])

    def test_timeout_and_failed_camera_stop_without_preparing(self):
        for camera_ok in (False, True):
            calls = []
            bridge = SimpleNamespace(call=lambda name, **kwargs: calls.append(name) or
                                     (7 if name == "commission_modules" else True))
            with self.subTest(camera_ok=camera_ok), commission_app.StageServer(
                    ("127.0.0.1", 0), seconds=0) as server, patch.object(
                        commission_gripper.subprocess, "run",
                        return_value=SimpleNamespace(returncode=0 if camera_ok else 78)):
                with self.assertRaises((RuntimeError, TimeoutError)):
                    commission_gripper.run_test(bridge, confirm=server.confirm)
            self.assertEqual(calls[-1], "commission_stop")
            self.assertNotIn("commission_prepare", calls)

    def test_heartbeat_failure_while_waiting_open_stops_sequence(self):
        calls = []
        bridge = SimpleNamespace(call=lambda name, **kwargs: calls.append(name) or True)
        heartbeat_calls = []
        with commission_app.StageServer(("127.0.0.1", 0), keepalive=lambda:
                heartbeat_calls.append("alive") or False) as server, patch.object(
                    commission_gripper, "preflight"):
            def confirm(prompt):
                if prompt.endswith("Type PREPARE: "):
                    self.assertEqual(heartbeat_calls, [])
                    server.step = 1
                    return "PREPARE"
                return server.confirm(prompt)
            with self.assertRaisesRegex(RuntimeError, "heartbeat refused"):
                commission_gripper.run_test(bridge, confirm=confirm)
        self.assertEqual(heartbeat_calls, ["alive"])
        self.assertEqual(calls, ["commission_prepare", "commission_stop"])


if __name__ == "__main__":
    unittest.main()
