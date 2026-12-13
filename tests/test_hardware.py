"""Exercise stationary diagnostics without connecting to any hardware."""

from contextlib import redirect_stdout
import io
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
import hardware_test


class HardwareTests(unittest.TestCase):
    def test_stationary_sequence_and_cleanup_on_faults(self):
        for outcome in ("success", "missing", "fault", "sensor_fault", "timeout", "disconnected"):
            with self.subTest(outcome=outcome):
                bridge = Mock()
                bridge.connect.return_value = outcome != "disconnected"
                states = iter([1, 2, 4, 1, 0])
                clock = [0.0]

                def call(method, *args, **kwargs):
                    self.assertEqual(kwargs, {"timeout": 2})
                    if method == "checkin_feedback_ready":
                        return outcome != "missing"
                    if method == "checkin_scan_state":
                        if outcome == "fault":
                            raise ConnectionError("MCU disconnected")
                        if outcome == "sensor_fault":
                            return -1
                        return 1 if outcome == "timeout" else next(states)
                    diagnostics = {"checkin_module_mask": 7, "checkin_distance_mm": -1,
                                   "checkin_distance_i2c": 4, "checkin_fault": 2,
                                   "checkin_distance_model": 0xEBAA, "checkin_distance_raw_status": 0,
                                   "checkin_distance_signal_kcps": 0, "checkin_distance_ambient_kcps": 24,
                                   "checkin_distance_threshold_kcps": 1024}
                    if method in diagnostics:
                        return diagnostics[method]
                    return True

                def sleep(seconds):
                    clock[0] += seconds

                bridge.call.side_effect = call
                factory = Mock(return_value=bridge)
                router = SimpleNamespace(Bridge=factory, DEFAULT_ADDRESS="default")
                with (patch.dict(sys.modules, {"arduino.router_bridge": router}),
                      patch.dict(hardware_test.os.environ, {"APP_SOCKET": "test-socket"}),
                      patch.object(hardware_test.time, "monotonic", side_effect=lambda: clock[0]),
                      patch.object(hardware_test.time, "sleep", side_effect=sleep),
                      redirect_stdout(io.StringIO())):
                    if outcome == "success":
                        hardware_test.modulino_check()
                    else:
                        with self.assertRaises((RuntimeError, ConnectionError, TimeoutError)) as error:
                            hardware_test.modulino_check()
                        if outcome == "sensor_fault":
                            self.assertIn("'distance_i2c': 4", str(error.exception))
                            self.assertIn("'fault': 2", str(error.exception))
                            self.assertIn("'distance_signal_kcps': 0", str(error.exception))
                            self.assertIn("'distance_ambient_kcps': 24", str(error.exception))
                            self.assertIn("'distance_threshold_kcps': 1024", str(error.exception))
                factory.assert_called_once_with("test-socket")
                bridge.connect.assert_called_once_with(timeout=5)
                bridge.disconnect.assert_called_once()
                calls = [(call.args[0], call.args[1:]) for call in bridge.call.call_args_list]
                self.assertNotIn("checkin_arm_start", [name for name, _ in calls])
                if outcome == "disconnected":
                    self.assertEqual(calls, [])
                else:
                    self.assertEqual(calls[-1], ("checkin_stop", ()))
                signals = [args[0] for name, args in calls if name == "checkin_signal"]
                self.assertEqual(signals, [] if outcome in ("missing", "disconnected") else
                                 [0, 1, 2] if outcome == "success" else [0])

    def test_camera_frame_is_released_and_never_saved(self):
        camera = Mock()
        camera.read.return_value = True, SimpleNamespace(size=6, shape=(2, 3, 1))
        cv2 = SimpleNamespace(VideoCapture=Mock(return_value=camera), error=RuntimeError)
        with patch.dict(sys.modules, {"cv2": cv2}), redirect_stdout(io.StringIO()):
            self.assertTrue(hardware_test.camera_check("0"))
        cv2.VideoCapture.assert_called_once_with(0)
        camera.release.assert_called_once()

    def test_camera_failure_still_runs_modulinos(self):
        for failure in (None, subprocess.TimeoutExpired("camera", 10), OSError("camera error")):
            with (patch.object(sys, "argv", ["hardware_test.py"]),
                  patch.object(hardware_test.subprocess, "run", return_value=SimpleNamespace(returncode=1),
                               side_effect=failure) as run,
                  patch.object(hardware_test, "modulino_check") as check,
                  redirect_stdout(io.StringIO())):
                self.assertEqual(hardware_test.main(), 1)
            check.assert_called_once()
            run.assert_called_once_with([sys.executable, str(Path(hardware_test.__file__).resolve()),
                                         "--camera-only"], timeout=10, check=False)

    def test_camera_worker_does_not_connect_to_mcu_or_spawn_again(self):
        with (patch.object(sys, "argv", ["hardware_test.py", "--camera-only", "--camera", "/dev/video4"]),
              patch.object(hardware_test, "camera_check", return_value=True) as camera,
              patch.object(hardware_test, "modulino_check") as modules,
              patch.object(hardware_test.subprocess, "run") as run):
            self.assertEqual(hardware_test.main(), 0)
        camera.assert_called_once_with("/dev/video4")
        modules.assert_not_called()
        run.assert_not_called()
