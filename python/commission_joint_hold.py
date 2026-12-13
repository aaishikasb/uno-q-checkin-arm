"""One supervised M1-only test, with a full-power hold and a visible ten-degree jog."""

import sys
import time

from commission_gripper import preflight


def run_test(bridge, camera=None, confirm=input):
    phases = {4: "hold 90", 5: "move to 100", 6: "hold 100", 7: "return to 90", 8: "hold 90", 9: "complete"}

    def command(name, timeout=2):
        if bridge.call(name, timeout=timeout) is not True:
            raise RuntimeError(f"{name} refused; stop and review the setup.")

    try:
        preflight(bridge, camera)
        if confirm("V4 and 5 V / 4 A supply verified; arm supported; servo supply physically OFF. Type PREPARE: ") != "PREPARE":
            raise RuntimeError("Preparation cancelled.")
        command("commission_prepare")
        if confirm("Connect the verified supply. The firmware keeps the shared servo rail off. Type OPEN: ") != "OPEN":
            raise RuntimeError("Power confirmation cancelled.")
        command("commission_open")
        if confirm("Only M1/base will move: soft-start to 90 degrees, hold three seconds, move to 100 and back, then power off. Disconnect immediately if strained. Type EXERCISE: ") != "EXERCISE":
            raise RuntimeError("Movement cancelled.")
        deadline = time.monotonic() + 20
        command("commission_exercise", timeout=15)
        print("M1: soft-start command returned; full-power hold and ten-degree jog are in progress.", flush=True)
        previous = None
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError("M1 test exceeded twenty seconds; stopping without retry.")
            state = bridge.call("commission_state", timeout=2)
            if type(state) is not int or state not in phases:
                raise RuntimeError(f"M1 test stopped or returned an unexpected state: {state!r}.")
            if state != previous:
                print(f"M1 phase: {phases[state]}.", flush=True)
                previous = state
            if state == 9:
                break
            command("commission_alive")
            time.sleep(0.2)
        print("M1 sequence completed once; rail off and servo detached. Confirm physical movement separately.", flush=True)
    finally:
        failed = sys.exc_info()[0] is not None
        try:
            command("commission_stop")
        except Exception:
            if not failed:
                raise
            print("Stop could not be confirmed. Disconnect servo power; the MCU watchdog is active.", file=sys.stderr)


if __name__ == "__main__":
    from commission_app import main
    raise SystemExit(main(run_test, heartbeat="commission_alive"))
