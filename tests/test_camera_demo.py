"""Scan the printable demo tickets through the real decoder without opening a camera."""

from concurrent.futures import Future
from contextlib import redirect_stdout
from importlib.util import find_spec
import io
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
import main as scanner


class CameraDemoTests(unittest.TestCase):
    @unittest.skipUnless(find_spec("cv2"), "Install the project's OpenCV dependency")
    def test_ticket_duplicate_and_wrong_event_with_real_decoder(self):
        import cv2

        fixtures = Path(__file__).parent / "fixtures"
        ticket = cv2.imread(str(fixtures / "demo-ticket.png"))
        wrong = cv2.imread(str(fixtures / "wrong-event.png"))
        self.assertIsNotNone(ticket)
        self.assertIsNotNone(wrong)
        blank = ticket.copy()
        blank.fill(255)
        frames = [blank] * 2 + [ticket] * 6 + [blank] * 4 + [ticket] * 5 + [wrong] * 5
        camera = Mock()
        camera.read.side_effect = ((True, frame.copy()) for frame in frames)

        # Complete each worker job between frames to keep the debounce check deterministic.
        def submit(function, *args):
            result = Future()
            result.set_result(function(*args))
            return result

        pool = Mock()
        pool.submit.side_effect = submit
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            lock = Path(directory) / ".booth-locked"
            lock.write_text("staff lock")
            with (patch.object(sys, "argv", ["main.py", "--camera-demo", "--camera", "0"]),
                  patch.dict(scanner.os.environ, {"USE_BRIDGE": "1", "CAMERA": "/dev/video3"}, clear=True),
                  patch.dict(sys.modules, {"arduino.router_bridge": None}),
                  patch.object(scanner, "LOCK_FILE", lock),
                  patch.object(scanner, "AUTH_CHECK_SECONDS", 1),
                  patch.object(scanner, "Luma") as luma,
                  patch.object(scanner, "LumaBrowser") as browser,
                  patch.object(scanner, "ThreadPoolExecutor", return_value=pool),
                  patch.object(scanner.time, "monotonic", side_effect=lambda: camera.read.call_count * 0.5),
                  patch.object(scanner.time, "sleep"),
                  patch.object(cv2, "VideoCapture", return_value=camera) as open_camera,
                  patch.object(cv2, "imshow") as show,
                  patch.object(cv2, "waitKey", side_effect=lambda _:
                               ord("q") if camera.read.call_count == len(frames) else -1),
                  patch.object(cv2, "destroyAllWindows"), redirect_stdout(output)):
                self.assertEqual(scanner.run(), 0)
            self.assertEqual(lock.read_text(), "staff lock")
        luma.assert_not_called()
        browser.assert_not_called()
        open_camera.assert_called_once_with(0)
        self.assertTrue(show.called)
        camera.release.assert_called_once()
        results = re.findall(r"^DEMO \[(success|duplicate|error)\]", output.getvalue(), re.MULTILINE)
        self.assertEqual(results, ["success", "duplicate", "error"], output.getvalue())
