"""Linux launcher checks: refusal paths must never start the controller."""
import fcntl
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(sys.platform.startswith('linux') and shutil.which('flock'), 'UNO Q/Linux launcher')
class StationLauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'deploy').mkdir()
        self.script = self.root / 'deploy/start-buttons-station.sh'
        shutil.copyfile(Path(__file__).resolve().parents[1] / 'deploy/start-buttons-station.sh', self.script)
        self.boot = self.root / 'deploy/start-buttons-boot.sh'
        shutil.copyfile(Path(__file__).resolve().parents[1] / 'deploy/start-buttons-boot.sh', self.boot)
        # There is deliberately no environment or controller: refusal must precede either.

    def run_launcher(self):
        return subprocess.run(['bash', str(self.script)], input='\n', text=True,
                              capture_output=True, timeout=5)

    def test_uncertain_attendance_is_preserved(self):
        lock = self.root / '.booth-locked'
        lock.write_text('unresolved test attendance')
        result = self.run_launcher()
        self.assertEqual(result.returncode, 1)
        self.assertIn('Unresolved scan', result.stdout)
        self.assertEqual(lock.read_text(), 'unresolved test attendance')

    def test_second_launcher_cannot_start(self):
        with (self.root / '.station-running.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.run_launcher()
        self.assertEqual(result.returncode, 1)
        self.assertIn('already running', result.stdout)

    def test_launchers_require_a_stable_camera_path(self):
        for camera in ('0', '/dev/video2', ''):
            (self.root / '.env').write_text(f'CAMERA={camera}\n')
            for script, status in ((self.script, 1), (self.boot, 78)):
                with self.subTest(camera=camera, launcher=script.name):
                    result = subprocess.run(['bash', str(script)], input='\n', text=True,
                                            capture_output=True, timeout=5)
                    self.assertEqual(result.returncode, status)
                    self.assertIn('/dev/v4l/by-id/', result.stdout)

    def test_boot_preserves_uncertain_attendance(self):
        lock = self.root / '.booth-locked'
        lock.write_text('pending')
        result = subprocess.run(['bash', str(self.boot)], capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 78)
        self.assertEqual(lock.read_text(), 'pending')

    def test_boot_refuses_existing_launcher(self):
        with (self.root / '.station-running.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = subprocess.run(['bash', str(self.boot)], capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 75)


if __name__ == '__main__':
    unittest.main()
