"""Native Luma station: staff-confirmed Distance mode or automatic-result Buttons mode."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import selectors
import signal
import sys
import time

from checkin import BoothLocked, CheckInError
from hardware_test import camera_check
from luma_browser import LumaBrowser

ROOT = Path(__file__).resolve().parent.parent


def confirmed_signal(text):
    # Only explicit staff read-back or a verified native result may map to feedback.
    return {"CHECKED": 2, "DUPLICATE": 3, "REJECTED": 4}.get(text.strip())


def stop_service(_signum, _frame):
    raise KeyboardInterrupt('Service stop requested')


def run(bridge, browser, event, lock, *, arm=False, camera=None, buttons=False, service=False):
    def command(name, *args):
        if bridge.call(name, *args, timeout=30 if name == 'checkin_arm_start' else 2) is not True:
            raise CheckInError(f"{name} refused; station stopped.")

    pending = None
    pending_result = None
    scanning = False
    awaiting = False
    next_auth = 0
    last_heartbeat = 0
    stop_hint = 'Stop the station service' if service else 'Q stops'
    with ThreadPoolExecutor(max_workers=1) as worker, selectors.DefaultSelector() as inputs:
        try:
            if not service:
                inputs.register(sys.stdin, selectors.EVENT_READ)
            command('checkin_stop')
            if buttons:
                mode = bridge.call('checkin_control_mode', timeout=2)
                if type(mode) is not int or mode != 1:
                    raise CheckInError('Load the Buttons firmware before using --buttons.')
            if lock.exists():
                raise BoothLocked('Resolve the previous uncertain attendance, then run --login.')
            command('checkin_feedback_ready')
            worker.submit(browser.check_event_session, event).result()
            if not camera_check(camera):
                raise CheckInError('Fresh USB camera frame required.')
            if arm:
                command('checkin_arm_start')
            command('checkin_signal', 0)
            next_auth = time.monotonic() + 60
            print('STATION READY: ' + ('A scans, B repeats the last result, C resumes after result and staff clear-path check. ' if buttons else 'Approach Distance. ') + stop_hint + '. Success requires a verified Luma result.', flush=True)
            while True:
                now = time.monotonic()
                if now - last_heartbeat >= 2:
                    command('checkin_alive')
                    last_heartbeat = now
                phase = bridge.call('checkin_scan_state', timeout=2)
                if buttons and type(phase) is int and phase == -1:
                    fault = bridge.call('checkin_fault', timeout=2)
                    if type(fault) is int and fault == 0:
                        print('Controller stopped; no hardware fault reported.', flush=True)
                        return
                if type(phase) is not int or phase not in range(5):
                    raise CheckInError('MCU stopped: check the input module and hardware before restarting.')
                if pending is not None and pending.done():
                    pending.result()
                    pending = None
                    if scanning:
                        command('checkin_signal', 1)
                        awaiting = True
                        print('LUMA SCANNING: ' + ('Waiting for a verified native result; feedback is automatic. ' if buttons else 'Read the attendee/result, then type CHECKED, DUPLICATE, or REJECTED. ') + stop_hint + '; unresolved attendance remains locked.', flush=True)
                    next_auth = now + 60
                result = None
                if buttons and awaiting:
                    if pending_result is None:
                        pending_result = worker.submit(browser.poll_express_result, event)
                    elif pending_result.done():
                        native = pending_result.result()
                        pending_result = None
                        if native is not None:
                            result = confirmed_signal(native)
                            if result is None:
                                raise BoothLocked('Unrecognized native scan result; reconcile attendance before restart.')
                for _key, _mask in inputs.select(timeout=.05):
                    line = sys.stdin.readline()
                    if not line or line.strip().upper() == 'Q':
                        return
                    if buttons:
                        print('Buttons mode uses automatic native results; Q stops.', flush=True)
                        continue
                    result = confirmed_signal(line)
                    if not awaiting or result is None:
                        result = None
                        print('No result accepted. Wait for LUMA SCANNING, then confirm its displayed result.', flush=True)
                if awaiting and result is not None:
                    # Close the native camera before permitting the next dance/scan cycle.
                    pending = worker.submit(browser.finish_express_result if buttons else browser.check_event_session, event)
                    scanning = awaiting = False
                    while not pending.done():
                        command('checkin_alive')
                        time.sleep(.1)
                    pending.result()
                    pending = None
                    command('checkin_signal', result)
                    lock.unlink()
                    phase = 4
                    next_auth = time.monotonic() + 60
                    print(('Native result' if buttons else 'Staff-confirmed result') + ' sent to Pixels/Buzzer. ' + ('Check the path is clear, then press C to resume.' if buttons else 'Step clear to re-arm.'), flush=True)
                if phase == 2 and not scanning and pending is None:
                    # Native Express may write attendance; persist uncertainty before opening it.
                    lock.write_text('Native scanner active: staff must reconcile its attendance result.\n')
                    lock.chmod(0o600)
                    scanning = True
                    pending = worker.submit(browser.open_express, event, automatic_result=buttons)
                elif phase == 0 and not scanning and pending is None and now >= next_auth:
                    command('checkin_stop')
                    pending = worker.submit(browser.check_event_session, event)
                    # Authentication is refreshed only while parked; restart after verification.
                    while not pending.done():
                        command('checkin_alive')
                        time.sleep(.1)
                    pending.result()
                    pending = None
                    if arm:
                        command('checkin_arm_start')
                    command('checkin_signal', 0)
                    next_auth = time.monotonic() + 60
        finally:
            try:
                command('checkin_stop')
            finally:
                if pending is not None:
                    try:
                        pending.result()
                    except Exception:
                        pass
                if pending_result is not None:
                    try:
                        pending_result.result()
                    except Exception:
                        pass
                worker.submit(browser.close).result()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--arm', action='store_true')
    parser.add_argument('--camera', default=None)
    parser.add_argument('--buttons', action='store_true', help='Use the Buttons firmware: A scans, B repeats the last result, C resumes')
    parser.add_argument('--service', action='store_true', help='Run Buttons mode without terminal input; SIGTERM stops the station')
    args = parser.parse_args()
    if args.service and not args.buttons:
        parser.error('--service requires --buttons')
    from arduino.router_bridge import Bridge, DEFAULT_ADDRESS
    bridge = Bridge(os.getenv('APP_SOCKET', DEFAULT_ADDRESS))
    browser = LumaBrowser(os.getenv('LUMA_BROWSER_PROFILE', str(ROOT / '.luma-browser')), 'Check In', True)
    previous_sigterm = signal.signal(signal.SIGTERM, stop_service) if args.service else None
    try:
        if not bridge.connect(timeout=5):
            raise CheckInError('Cannot connect to arduino-router.')
        run(bridge, browser, os.getenv('LUMA_EVENT_ID', ''), ROOT / '.booth-locked', arm=args.arm, camera=args.camera, buttons=args.buttons, service=args.service)
        return 0
    except (Exception, KeyboardInterrupt) as error:
        print(f'STATION STOPPED: {error}', flush=True)
        return 78
    finally:
        bridge.disconnect()
        if args.service:
            signal.signal(signal.SIGTERM, previous_sigterm)


if __name__ == '__main__':
    raise SystemExit(main())
