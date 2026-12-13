import io
from contextlib import nullcontext
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python'))
import staff_station

class StaffStationTests(unittest.TestCase):
    def exercise(self, reply, buttons=False, controller_stop=False, service=False, terminate=False):
        class Bridge:
            phase = -1
            calls = []
            def call(self, name, *args, **kwargs):
                self.calls.append((name, args))
                if name == 'checkin_control_mode': return 1
                if name == 'checkin_fault': return 0
                if name == 'checkin_scan_state': return self.phase
                if name == 'checkin_signal': self.phase = {0: 2, 1: 3, 2: 4, 3: 4, 4: 4}[args[0]]
                if name == 'checkin_stop': self.phase = -1
                return True
        bridge = Bridge()
        class Browser:
            opened = 0
            closed = False
            def check_event_session(self, event): pass
            def open_express(self, event, *, automatic_result=False): self.opened += 1
            def poll_express_result(self, event): return 'DUPLICATE'
            def finish_express_result(self, event): self.check_event_session(event)
            def close(self): self.closed = True
        browser = Browser()
        class Inputs:
            sent = False
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def register(self, *args):
                if service: raise AssertionError('Service must not register stdin')
            def select(self, **kwargs):
                if terminate and bridge.phase == 3:
                    staff_station.stop_service(None, None)
                if bridge.phase == 3 and not self.sent and not buttons:
                    self.sent = True
                    return [(None, None)]
                if bridge.phase == 4:
                    if controller_stop or service:
                        bridge.phase = -1
                        return []
                    return [(None, None)]
                return []
        with tempfile.TemporaryDirectory() as directory:
            lock = Path(directory) / 'lock'
            with patch.object(staff_station.selectors, 'DefaultSelector', Inputs), patch.object(staff_station, 'camera_check', return_value=True), patch.object(sys, 'stdin', io.StringIO(reply+'\nQ\n')):
                with self.assertRaises(KeyboardInterrupt) if terminate else nullcontext():
                    staff_station.run(bridge, browser, 'evt-test', lock, buttons=buttons, service=service)
            self.assertTrue(browser.closed)
            self.assertEqual(browser.opened, 1)
            self.assertEqual(lock.exists(), terminate or (reply == 'Q' and not buttons))
            self.assertEqual(any(name == 'checkin_signal' and args == (2,) for name,args in bridge.calls), reply == 'CHECKED' and not buttons)
            self.assertEqual(any(name == 'checkin_signal' and args == (3,) for name,args in bridge.calls), buttons and not terminate)
            self.assertFalse(any(name == 'checkin_arm_start' for name,args in bridge.calls))
            self.assertEqual(bridge.calls[-1][0], 'checkin_stop')
    def test_staff_confirmed_result_and_rearm_without_duplicate_scan(self): self.exercise('CHECKED')
    def test_uncertain_native_session_retains_lock_without_success(self): self.exercise('Q')
    def test_buttons_native_duplicate_sends_feedback_without_staff_command(self): self.exercise('Q', buttons=True)
    def test_controller_stop_without_fault_is_normal(self): self.exercise('Q', buttons=True, controller_stop=True)
    def test_service_processes_native_result_without_stdin(self): self.exercise('', buttons=True, service=True)
    def test_service_termination_stops_and_preserves_uncertain_scan(self): self.exercise('', buttons=True, service=True, terminate=True)
    def test_service_requires_buttons(self):
        with patch.object(sys, 'argv', ['staff_station.py', '--service']), self.assertRaises(SystemExit) as result:
            staff_station.main()
        self.assertEqual(result.exception.code, 2)
    def test_only_explicit_result_commands(self):
        self.assertIsNone(staff_station.confirmed_signal('a decoded QR'))
        self.assertEqual(staff_station.confirmed_signal('DUPLICATE'),3)
        self.assertEqual(staff_station.confirmed_signal('REJECTED'),4)
