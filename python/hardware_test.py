"""Stationary UNO Q camera/Modulino smoke test; no Luma writes or arm initialization."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import time


def camera_check(source=None):
    if source is None:
        sources = []
        for device in sorted(Path("/sys/class/video4linux").glob("video*")):
            if "usb" in str((device / "device").resolve()).lower():
                sources.append(str(Path("/dev") / device.name))
    else:
        sources = [int(source) if source.isdecimal() else source]
    if not sources:
        print("CAMERA FAIL: no USB video device found; continuing with Modulinos.", flush=True)
        return False
    try:
        import cv2
    except ImportError as error:
        print(f"CAMERA FAIL: OpenCV could not load ({error}); continuing with Modulinos.", flush=True)
        return False
    for source in sources:
        camera = cv2.VideoCapture(source)
        try:
            if camera.isOpened():
                ok, frame = camera.read()
                if ok and frame is not None and frame.size:
                    print(f"CAMERA PASS: {source}, readable {frame.shape[1]}x{frame.shape[0]} frame; not saved.", flush=True)
                    return True
        except cv2.error as error:
            print(f"Camera {source}: {error}", flush=True)
        finally:
            camera.release()
    print("CAMERA FAIL: no readable frame; continuing with Modulinos.", flush=True)
    return False


def modulino_check():
    from arduino.router_bridge import Bridge, DEFAULT_ADDRESS

    bridge = Bridge(os.getenv("APP_SOCKET", DEFAULT_ADDRESS))
    connected = False

    def command(name, *args):
        if bridge.call(name, *args, timeout=2) is not True:
            raise RuntimeError(f"{name} refused; check firmware and Modulinos.")

    def wait_for(target, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            command("checkin_alive")
            state = bridge.call("checkin_scan_state", timeout=2)
            if state == target:
                return
            if state not in (0, 1, 2, 3, 4):
                diagnostics = {name: bridge.call(f"checkin_{name}", timeout=2)
                               for name in ("module_mask", "distance_mm", "distance_i2c", "fault",
                                            "distance_model", "distance_raw_status", "distance_signal_kcps",
                                            "distance_ambient_kcps", "distance_threshold_kcps")}
                raise RuntimeError(f"MCU stopped: {diagnostics}. Fault codes: 1 heartbeat, 2 I2C, 3 invalid range.")
            time.sleep(0.25)
        raise TimeoutError(f"Distance test timed out waiting for state {target}.")

    try:
        connected = bridge.connect(timeout=5)
        if not connected:
            raise RuntimeError("Cannot reach arduino-router; check its service and APP_SOCKET.")
        command("checkin_stop")
        command("checkin_feedback_ready")
        print("MODULINOS: Distance, Buzzer and Pixels reported present at firmware startup.", flush=True)
        print("Keep a broad target in view: approach within 300 mm, then move it to 500–600 mm. "
              "The 45-second approach window still stops after one second of invalid range. Motion stays disabled.", flush=True)
        command("checkin_signal", 0)
        wait_for(2, 45)
        command("checkin_signal", 1)
        print("CHECKING CUE: Pixels should be blue.", flush=True)
        time.sleep(1)
        command("checkin_signal", 2)
        print("SUCCESS CUE: green and one beep. Synthetic result; no attendee checked in.", flush=True)
        print("Move beyond 450 mm within 30 seconds; keep a measurable background in view.", flush=True)
        wait_for(0, 30)
        print("DISTANCE PASS: approach and clear transitions observed.", flush=True)
    finally:
        try:
            if connected:
                command("checkin_stop")
                print("STOP CUE: flashing red and three beeps. Test finished; arm remains disabled.", flush=True)
                time.sleep(1.2)
        finally:
            bridge.disconnect()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--camera", help="Camera index or path; otherwise detect USB video devices")
    parser.add_argument("--camera-only", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.camera_only:
        try:
            return 0 if camera_check(args.camera) else 1
        except Exception as error:
            print(f"CAMERA FAIL: {error}; continuing with Modulinos.", flush=True)
            return 1
    print("Stationary hardware test. Verify LEDs and beeps by observation; Braccio motion/calibration are not tested.", flush=True)
    camera_command = [sys.executable, str(Path(__file__).resolve()), "--camera-only"]
    if args.camera is not None:
        camera_command.extend(["--camera", args.camera])
    try:
        # A failing USB driver may block in read(); run kills and reaps the child on timeout.
        camera_ok = subprocess.run(camera_command, timeout=10, check=False).returncode == 0
    except subprocess.TimeoutExpired:
        print("CAMERA FAIL: frame check exceeded 10 seconds; continuing with Modulinos.", flush=True)
        camera_ok = False
    except OSError as error:
        print(f"CAMERA FAIL: {error}; continuing with Modulinos.", flush=True)
        camera_ok = False
    try:
        modulino_check()
    except (Exception, KeyboardInterrupt) as error:
        print(f"MODULINO TEST FAILED/INTERRUPTED: {error}", flush=True)
        return 1
    print("Modulino commands completed. Confirm the physical light/sound cues before calling them verified.", flush=True)
    return 0 if camera_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
