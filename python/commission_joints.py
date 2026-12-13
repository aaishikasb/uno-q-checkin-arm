"""One supervised M1–M5 sequence; the firmware consumes each joint once."""

import sys
import time

from commission_gripper import preflight


def run_test(bridge, camera=None, confirm=input):
    deadline = time.monotonic() + 120

    def command(name, *args, timeout=2):
        if bridge.call(name, *args, timeout=timeout) is not True:
            raise RuntimeError(f"{name} refused; stop and review the setup.")

    try:
        preflight(bridge, camera)
        if confirm("V4 shield verified; arm supported; M1–M5 connected; servo rail physically OFF. Type PREPARE: ") != "PREPARE":
            raise RuntimeError("Preparation cancelled.")
        command("commission_prepare")
        if confirm("Connect the verified servo supply. The firmware keeps its servo rail off until the sequence. Type OPEN: ") != "OPEN":
            raise RuntimeError("Power confirmation cancelled.")
        command("commission_open")
        if confirm("Keep the arm supported and all five joint paths clear. Each joint first moves to 90 degrees, then 95 and back. Type EXERCISE for the single M1–M5 sequence: ") != "EXERCISE":
            raise RuntimeError("Joint sequence cancelled.")
        for index, name in enumerate(("base", "shoulder", "elbow", "wrist vertical", "wrist rotation"), 1):
            if time.monotonic() >= deadline:
                raise TimeoutError("Commissioning session expired; remaining joints will not run.")
            print(f"M{index} {name}: starting one reference-and-exercise command.", flush=True)
            command("commission_joint", index, timeout=15)
            print(f"M{index} {name}: command completed, servo rail off. Physical movement needs operator confirmation.", flush=True)
        print("M1–M5 sequence commands completed once; servo rail disabled. Production motion remains disabled.", flush=True)
    finally:
        failed = sys.exc_info()[0] is not None
        try:
            command("commission_stop")
        except Exception:
            if not failed:
                raise
            print("Stop could not be confirmed. Disconnect servo power; the MCU session is time-limited.", file=sys.stderr)


if __name__ == "__main__":
    from commission_app import main
    raise SystemExit(main(run_test, heartbeat="commission_alive"))
