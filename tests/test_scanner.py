"""Exercise the camera/Bridge handshake without a camera, network or physical movement."""

from concurrent.futures import Future
from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
import main as scanner
from checkin import BoothLocked, CheckIn, CheckInError


class ScannerTests(unittest.TestCase):
    def test_express_uses_native_luma_without_api_camera_or_bridge(self):
        with tempfile.TemporaryDirectory() as profile:
            writer = Mock(button_name="Check In")
            env = {"LUMA_EVENT_ID": "evt-test", "LUMA_BROWSER_PROFILE": profile, "USE_BRIDGE": "1"}
            with (patch.dict(scanner.os.environ, env, clear=True),
                  patch.object(sys, "argv", ["main.py", "--express"]),
                  patch.object(scanner, "LOCK_FILE", Path(profile) / ".booth-locked"),
                  patch.object(scanner, "LumaBrowser", return_value=writer),
                  patch.object(scanner, "ThreadPoolExecutor") as pool,
                  patch.object(scanner, "Luma") as api,
                  patch("builtins.input", return_value=""), redirect_stdout(io.StringIO())):
                self.assertEqual(scanner.run(), 0)
            writer.open_express.assert_called_once_with("evt-test")
            writer.close.assert_called_once()
            api.assert_not_called()
            pool.assert_not_called()

    def test_manager_login_needs_no_api_key_or_reserved_ticket(self):
        with tempfile.TemporaryDirectory() as profile:
            writer, engine = Mock(button_name="Check In"), Mock()
            env = {"LUMA_EVENT_ID": "evt-test", "LUMA_BROWSER_PROFILE": profile}
            with (patch.dict(scanner.os.environ, env, clear=True),
                  patch.object(sys, "argv", ["main.py", "--login"]),
                  patch.object(scanner, "LOCK_FILE", Path(profile) / ".booth-locked"),
                  patch.object(scanner, "LumaBrowser", return_value=writer),
                  patch.object(scanner, "BrowserCheckIn", return_value=engine) as factory,
                  patch.object(scanner, "Luma") as api,
                  patch("builtins.input", return_value=""), redirect_stdout(io.StringIO())):
                self.assertEqual(scanner.run(), 0)
            self.assertEqual(factory.call_args.args[:2], ("evt-test", writer))
            writer.check_event_session.assert_called_once_with("evt-test")
            engine.preflight.assert_not_called()
            api.assert_not_called()
            writer.check_in.assert_not_called()
            writer.close.assert_called_once()

    def test_only_settled_frames_can_check_in_and_missing_qr_times_out(self):
        for outcome in ("success", "invalid", "unconfirmed", "no_qr", "startup_lock",
                        "expired", "periodic_lock", "persisted_lock"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as profile:
                frame_number, phase, signals, decoded_frames = 0, 0, [], []
                actions = []
                lock_file = Path(profile) / ".booth-locked"
                if outcome == "persisted_lock":
                    lock_file.write_text("Previous session expired")
                ticket = {"id": "tkt-test", "is_captured": True, "checked_in_at": None}
                guest = {"id": "gst-test", "approval_status": "approved", "event_tickets": [ticket]}
                probe_guest = dict(guest, id="gst-probe", event_tickets=[dict(ticket, id="tkt-probe")])
                writer = Mock(button_name="Check In")

                def check_session(url):
                    actions.append("auth")
                    if outcome == "startup_lock" or (outcome == "periodic_lock" and actions.count("auth") > 1):
                        raise BoothLocked("session expired")
                writer.check_session.side_effect = check_session

                def check_in(url):
                    if outcome == "expired":
                        raise BoothLocked("session expired")
                    if outcome == "success":
                        ticket["checked_in_at"] = "2026-09-01T12:00:00Z"
                writer.check_in.side_effect = check_in

                def call(method, *args, **kwargs):
                    nonlocal phase
                    actions.append(method)
                    if method == "checkin_scan_state":
                        return phase if phase >= 3 else (0 if frame_number <= 3 else 1 if frame_number <= 6 else 2)
                    if method == "checkin_signal":
                        signals.append(args[0])
                        phase = 3 if args[0] == 1 else 4 if args[0] >= 2 else 0
                    return True

                def read():
                    nonlocal frame_number
                    actions.append("camera_read")
                    frame_number += 1
                    return frame_number <= 25, frame_number

                def decode(frame):
                    decoded_frames.append(frame)
                    if outcome == "no_qr":
                        return False, [], None, None
                    qr = "invalid" if outcome == "invalid" else "https://luma.com/check-in/evt-test?pk=g-test"
                    return True, [qr], [[0]], None

                def submit(fn, *args):
                    result = Future()
                    try:
                        result.set_result(fn(*args))
                    except Exception as exc:
                        result.set_exception(exc)
                    return result

                bridge, camera, pool = Mock(), Mock(), Mock()
                bridge.call.side_effect = call
                camera.read.side_effect = read
                pool.submit.side_effect = submit
                cv2 = Mock()
                cv2.VideoCapture.return_value = camera
                cv2.QRCodeDetector.return_value.detectAndDecodeMulti.side_effect = decode
                router = SimpleNamespace(Bridge=lambda _: bridge, DEFAULT_ADDRESS="fake")
                env = {"LUMA_EVENT_ID": "evt-test", "LUMA_API_KEY": "test", "CAMERA": "0",
                       "LUMA_CHECKIN_BUTTON": "Check In", "LUMA_BROWSER_PROFILE": profile,
                       "LUMA_PREFLIGHT_QR": "https://luma.com/check-in/evt-test?pk=g-probe"}
                with (patch.dict(sys.modules, {"cv2": cv2, "arduino.router_bridge": router}),
                      patch.dict(scanner.os.environ, env),
                      patch.object(sys, "argv", ["main.py", "--bridge", "--arm"]),
                      patch.object(scanner, "LOCK_FILE", lock_file),
                      patch.object(scanner, "AUTH_CHECK_SECONDS", 8 if outcome == "periodic_lock" else 60),
                      patch.object(scanner, "LumaBrowser", return_value=writer),
                      patch.object(scanner, "Luma", return_value=SimpleNamespace(
                          guest=lambda key: probe_guest if key == "g-probe" else guest)),
                      patch.object(scanner, "CheckIn", side_effect=lambda *a: CheckIn(*a, sleep=lambda _: None)),
                      patch.object(scanner, "ThreadPoolExecutor", return_value=pool),
                      patch.object(scanner.time, "monotonic", side_effect=lambda: frame_number),
                      patch.object(scanner.time, "sleep"), redirect_stdout(io.StringIO()),
                      redirect_stderr(io.StringIO())):
                    self.assertEqual(scanner.run(), scanner.STAFF_REQUIRED_EXIT)
                self.assertTrue(all(frame >= 8 for frame in decoded_frames))
                if outcome in ("startup_lock", "persisted_lock"):
                    self.assertEqual(signals, [])
                    self.assertEqual(decoded_frames, [])
                    cv2.VideoCapture.assert_not_called()
                    self.assertNotIn("checkin_arm_start", actions)
                    writer.check_in.assert_not_called()
                elif outcome == "periodic_lock":
                    self.assertEqual(signals, [0])
                    writer.check_in.assert_not_called()
                    self.assertEqual(actions.count("auth"), 2)
                elif outcome == "no_qr":
                    self.assertEqual(signals, [0, 4])
                    writer.check_in.assert_not_called()
                    self.assertLess(max(decoded_frames), 22)
                else:
                    self.assertEqual(decoded_frames, [8, 9, 10])
                    self.assertEqual(signals, [0, 1, 2] if outcome == "success" else
                                     [0, 4] if outcome == "invalid" else
                                     [0, 1])
                if outcome not in ("startup_lock", "persisted_lock"):
                    self.assertLess(actions.index("auth"), actions.index("checkin_arm_start"))
                    self.assertLess(actions.index("camera_read"), actions.index("checkin_arm_start"))
                    cv2.VideoCapture.assert_called_once_with(0)
                    camera.release.assert_called_once()
                self.assertEqual(lock_file.exists(), outcome in (
                    "startup_lock", "persisted_lock", "expired", "periodic_lock", "unconfirmed"))
                self.assertEqual(bridge.call.call_args.args[0], "checkin_stop")
                bridge.disconnect.assert_called_once()
                writer.close.assert_called_once()

    def test_periodic_auth_check_does_not_rescan_a_ticket_still_in_view(self):
        with tempfile.TemporaryDirectory() as profile:
            frame_number = 0
            scan_frames = []
            engine, camera, pool = Mock(), Mock(), Mock()
            writer = Mock(button_name="Check In")
            engine.scan.side_effect = lambda _: scan_frames.append(frame_number)

            def read():
                nonlocal frame_number
                frame_number += 1
                return frame_number <= 28, frame_number

            def decode(frame):
                # Removal still permits a later scan; a health check alone must not.
                codes = [] if 21 <= frame <= 23 else ["https://luma.com/check-in/evt-test?pk=g-test"]
                return bool(codes), codes, None, None

            def submit(fn, *args):
                result = Future()
                result.set_result(fn(*args))
                return result

            camera.read.side_effect = read
            pool.submit.side_effect = submit
            cv2 = Mock()
            cv2.VideoCapture.return_value = camera
            cv2.QRCodeDetector.return_value.detectAndDecodeMulti.side_effect = decode
            env = {"LUMA_EVENT_ID": "evt-test", "LUMA_API_KEY": "test", "CAMERA": "0",
                   "LUMA_CHECKIN_BUTTON": "Check In", "LUMA_BROWSER_PROFILE": profile,
                   "LUMA_PREFLIGHT_QR": "https://luma.com/check-in/evt-test?pk=g-probe"}
            with (patch.dict(sys.modules, {"cv2": cv2}), patch.dict(scanner.os.environ, env, clear=True),
                  patch.object(sys, "argv", ["main.py"]),
                  patch.object(scanner, "LOCK_FILE", Path(profile) / ".booth-locked"),
                  patch.object(scanner, "AUTH_CHECK_SECONDS", 6),
                  patch.object(scanner, "LumaBrowser", return_value=writer),
                  patch.object(scanner, "CheckIn", return_value=engine),
                  patch.object(scanner, "ThreadPoolExecutor", return_value=pool),
                  patch.object(scanner.time, "monotonic", side_effect=lambda: frame_number),
                  patch.object(scanner.time, "sleep"), redirect_stdout(io.StringIO()),
                  redirect_stderr(io.StringIO())):
                self.assertEqual(scanner.run(), scanner.STAFF_REQUIRED_EXIT)
            self.assertGreaterEqual(engine.preflight.call_count, 3)
            self.assertEqual(len(scan_frames), 2)
            self.assertLess(scan_frames[0], 21)
            self.assertGreater(scan_frames[1], 23)

    def test_shutdown_preserves_a_pending_booth_lock_and_releases_resources(self):
        for exit_mode in ("camera", "quit", "interrupt"):
            for worker_error in (BoothLocked, CheckInError):
                with self.subTest(exit_mode=exit_mode, worker_error=worker_error), tempfile.TemporaryDirectory() as profile:
                    frame_number = 0
                    pending = Future()
                    engine, camera, pool = Mock(), Mock(), Mock()
                    writer = Mock(button_name="Check In")

                    def read():
                        nonlocal frame_number
                        frame_number += 1
                        if frame_number > 5 and exit_mode == "interrupt":
                            raise KeyboardInterrupt()
                        return frame_number <= 5, frame_number

                    def submit(fn, *args):
                        if fn == engine.scan:
                            fn(*args)
                            return pending
                        if fn == writer.close:
                            # The single worker finishes the in-flight check-in before closing.
                            pending.set_exception(worker_error("Pending check-in failed"))
                        result = Future()
                        result.set_result(fn(*args))
                        return result

                    camera.read.side_effect = read
                    pool.submit.side_effect = submit
                    cv2 = Mock()
                    cv2.VideoCapture.return_value = camera
                    cv2.QRCodeDetector.return_value.detectAndDecodeMulti.return_value = (
                        True, ["https://luma.com/check-in/evt-test?pk=g-test"], None, None)
                    cv2.waitKey.side_effect = lambda _: ord("q") if exit_mode == "quit" and frame_number == 5 else -1
                    lock_file = Path(profile) / ".booth-locked"
                    env = {"LUMA_EVENT_ID": "evt-test", "LUMA_API_KEY": "test", "CAMERA": "0",
                           "LUMA_CHECKIN_BUTTON": "Check In", "LUMA_BROWSER_PROFILE": profile,
                           "LUMA_PREFLIGHT_QR": "https://luma.com/check-in/evt-test?pk=g-probe"}
                    with (patch.dict(sys.modules, {"cv2": cv2}), patch.dict(scanner.os.environ, env, clear=True),
                          patch.object(sys, "argv", ["main.py", "--preview"]),
                          patch.object(scanner, "LOCK_FILE", lock_file),
                          patch.object(scanner, "LumaBrowser", return_value=writer),
                          patch.object(scanner, "CheckIn", return_value=engine),
                          patch.object(scanner, "ThreadPoolExecutor", return_value=pool),
                          patch.object(scanner.time, "monotonic", side_effect=lambda: frame_number),
                          patch.object(scanner.time, "sleep"), redirect_stdout(io.StringIO()),
                          redirect_stderr(io.StringIO())):
                        self.assertEqual(scanner.run(), scanner.STAFF_REQUIRED_EXIT
                                         if worker_error is BoothLocked or exit_mode == "camera" else 0)
                    self.assertEqual(lock_file.exists(), worker_error is BoothLocked)
                    engine.scan.assert_called_once()
                    camera.release.assert_called_once()
                    writer.close.assert_called_once()
                    pool.shutdown.assert_called_once_with(wait=True)

    def test_camera_and_bridge_failures_stop_without_restart_or_initial_motion(self):
        fault_errors = {
            "start_pwm": "Servo PWM failure (MCU fault 4, driver error -95)",
            "stopped_pwm": "Servo PWM failure (MCU fault 4, driver error -95)",
            "start_pwm_no_detail": "Servo PWM failure (MCU fault 4, driver error unavailable)",
            "stopped_pwm_no_detail": "Servo PWM failure (MCU fault 4, driver error unavailable)",
            "stopped_distance": "Distance readings became invalid",
            "stopped_distance_legacy": "Distance readings became invalid",
            "fault_unavailable": "MCU fault details are unavailable",
            "uncalibrated": "Calibration and enabled firmware are required",
        }
        for failure in ("missing_modules", "socket", "connect", "rpc", "camera_open",
                        "camera_frame", "empty_frame", "heartbeat", "scan_state", "disconnect",
                        *fault_errors):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as profile:
                actions = []
                bridge, camera = Mock(), Mock()
                writer = Mock(button_name="Check In")
                camera.isOpened.return_value = failure != "camera_open"

                def read():
                    actions.append("camera_read")
                    if failure == "camera_frame" or actions.count("camera_read") > 2:
                        return False, None
                    if failure == "empty_frame":
                        return True, None
                    if failure == "disconnect" and actions.count("camera_read") > 1:
                        return False, None
                    return True, "frame"

                def call(method, *args, **kwargs):
                    actions.append(method)
                    if method == "checkin_feedback_ready":
                        if failure == "rpc":
                            raise TimeoutError("MCU unavailable")
                        return failure != "missing_modules"
                    if failure == "heartbeat" and method == "checkin_alive":
                        raise ConnectionError("Router disconnected")
                    if method == "checkin_arm_start":
                        return failure not in ("start_pwm", "start_pwm_no_detail", "fault_unavailable", "uncalibrated")
                    if method == "checkin_fault":
                        if failure == "fault_unavailable":
                            raise TimeoutError("Fault RPC unavailable")
                        return 4 if "pwm" in failure else 3 if failure.startswith("stopped_distance") else 0
                    if method == "checkin_pwm_error":
                        if failure.endswith(("no_detail", "legacy")):
                            raise ValueError("PWM detail RPC missing")
                        return -95 if failure in ("start_pwm", "stopped_pwm") else 0
                    if method == "checkin_scan_state":
                        if failure == "scan_state":
                            raise ValueError("RPC method missing")
                        if failure.startswith("stopped_"):
                            return -1
                        return 1
                    return True

                bridge.call.side_effect = call
                bridge.connect.return_value = failure != "connect"
                factory = Mock(return_value=bridge)
                if failure == "socket":
                    factory.side_effect = ValueError("Invalid socket address")
                camera.read.side_effect = read
                cv2 = Mock()
                cv2.VideoCapture.return_value = camera
                router = SimpleNamespace(Bridge=factory, DEFAULT_ADDRESS="fake")
                device = "/dev/v4l/by-id/usb-test-video-index0"
                lock_file = Path(profile) / ".booth-locked"
                env = {"LUMA_EVENT_ID": "evt-test", "LUMA_API_KEY": "test", "CAMERA": device,
                       "LUMA_CHECKIN_BUTTON": "Check In", "LUMA_BROWSER_PROFILE": profile,
                       "LUMA_PREFLIGHT_QR": "https://luma.com/check-in/evt-test?pk=g-probe"}
                errors = io.StringIO()
                with (patch.dict(sys.modules, {"cv2": cv2, "arduino.router_bridge": router}),
                      patch.dict(scanner.os.environ, env, clear=True),
                      patch.object(sys, "argv", ["main.py", "--bridge", "--arm"]),
                      patch.object(scanner, "LOCK_FILE", lock_file),
                      patch.object(scanner, "LumaBrowser", return_value=writer),
                      patch.object(scanner, "CheckIn") as engine,
                      patch.object(scanner.time, "sleep"), redirect_stdout(io.StringIO()),
                      redirect_stderr(errors)):
                    self.assertEqual(scanner.run(), scanner.STAFF_REQUIRED_EXIT)
                if failure in ("heartbeat", "scan_state", "disconnect", *fault_errors):
                    self.assertLess(actions.index("camera_read"), actions.index("checkin_arm_start"))
                else:
                    self.assertNotIn("checkin_arm_start", actions)
                if failure not in ("missing_modules", "socket", "connect", "rpc"):
                    cv2.VideoCapture.assert_called_once_with(device)
                    camera.release.assert_called_once()
                else:
                    cv2.VideoCapture.assert_not_called()
                if failure != "socket":
                    self.assertEqual(actions[-1], "checkin_stop")
                    bridge.disconnect.assert_called_once()
                self.assertFalse(lock_file.exists())
                writer.close.assert_called_once()
                engine.return_value.scan.assert_not_called()
                if failure in fault_errors:
                    self.assertIn(fault_errors[failure], errors.getvalue())
                    self.assertEqual(actions.count("checkin_arm_start"), 1)
                    self.assertIn("checkin_fault", actions)
                    self.assertIn("checkin_pwm_error", actions)
                    if "pwm" in failure:
                        self.assertIn("cannot be cleared by restarting the scanner", errors.getvalue())

    def test_only_successful_staff_login_clears_the_persistent_lock(self):
        with tempfile.TemporaryDirectory() as profile:
            lock_file = Path(profile) / ".booth-locked"
            lock_file.write_text("Session expired")
            writer = Mock(button_name="Check In")
            guest = {"id": "gst-probe", "approval_status": "approved", "event_tickets": [
                {"id": "tkt-probe", "is_captured": True, "checked_in_at": None}]}
            env = {"LUMA_EVENT_ID": "evt-test", "LUMA_API_KEY": "test",
                   "LUMA_CHECKIN_BUTTON": "Check In", "LUMA_BROWSER_PROFILE": profile,
                   "LUMA_PREFLIGHT_QR": "https://luma.com/check-in/evt-test?pk=g-probe"}
            with (patch.dict(scanner.os.environ, env),
                  patch.object(sys, "argv", ["main.py", "--login"]),
                  patch.object(scanner, "LOCK_FILE", lock_file),
                  patch.object(scanner, "LumaBrowser", return_value=writer),
                  patch.object(scanner, "Luma", return_value=SimpleNamespace(guest=lambda _: guest)),
                  patch("builtins.input", return_value=""), redirect_stdout(io.StringIO()),
                  redirect_stderr(io.StringIO())):
                writer.check_session.side_effect = BoothLocked("Still signed out")
                self.assertEqual(scanner.run(), scanner.STAFF_REQUIRED_EXIT)
                self.assertEqual(lock_file.read_text(), "Session expired")
                writer.check_session.side_effect = None
                self.assertEqual(scanner.run(), 0)
                self.assertFalse(lock_file.exists())
                writer.check_in.assert_not_called()


if __name__ == "__main__":
    unittest.main()
