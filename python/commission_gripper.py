"""Supervised, one-shot V4 gripper commissioning; never enables production motion."""

import argparse
import os
from pathlib import Path
import subprocess
import sys


def preflight(bridge, camera=None):
    command = [sys.executable, str(Path(__file__).with_name("hardware_test.py")), "--camera-only"]
    if camera is not None:
        command.extend(["--camera", camera])
    if subprocess.run(command, timeout=10, check=False).returncode != 0:
        raise RuntimeError("A fresh readable camera frame is required.")
    if bridge.call("commission_modules", timeout=2) != 7:
        raise RuntimeError("Distance, Buzzer and Pixels must all report present.")
    if bridge.call("commission_enabled", timeout=2) is not True:
        raise RuntimeError("Activation is compiled off. Review the physical setup before enabling this separate sketch.")


def run_test(bridge, camera=None, confirm=input):
    def command(name, timeout=2):
        if bridge.call(name, timeout=timeout) is not True:
            raise RuntimeError(f"{name} refused; stop and review the setup.")

    try:
        preflight(bridge, camera)
        if confirm("V4 shield verified; arm supported; gripper empty; M1–M5 isolated; servo rail physically OFF. Type PREPARE: ") != "PREPARE":
            raise RuntimeError("Preparation cancelled.")
        command("commission_prepare")
        if confirm("Connect the verified servo supply, keep clear of the gripper's full opening path. Type OPEN: ") != "OPEN":
            raise RuntimeError("Opening cancelled.")
        command("commission_open", timeout=15)
        if confirm("Observe that only the empty gripper opened without strain. Type EXERCISE for one 10→15→10 degree cycle: ") != "EXERCISE":
            raise RuntimeError("Exercise cancelled.")
        command("commission_exercise", timeout=5)
        print("Cycle commands completed; servo rail disabled. Confirm physical movement before calling the gripper tested.")
    finally:
        failed = sys.exc_info()[0] is not None
        try:
            command("commission_stop")
        except Exception:
            if not failed:
                raise
            print("Stop could not be confirmed. Disconnect servo power; the MCU session is time-limited.", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--camera", help="Camera index or path; otherwise detect USB video devices")
    args = parser.parse_args()
    from arduino.router_bridge import Bridge, DEFAULT_ADDRESS
    bridge = Bridge(os.getenv("APP_SOCKET", DEFAULT_ADDRESS))
    try:
        if not bridge.connect(timeout=5):
            raise RuntimeError("Cannot reach arduino-router.")
        run_test(bridge, args.camera)
        return 0
    except (Exception, KeyboardInterrupt) as error:
        print(f"COMMISSIONING STOPPED: {error}", file=sys.stderr)
        return 78
    finally:
        bridge.disconnect()


if __name__ == "__main__":
    raise SystemExit(main())
