"""One supervised three-cycle fluid M2–M5 dance; M1 excluded and M6 fixed."""

import sys
import time

from commission_gripper import preflight


def run_test(bridge, camera=None, confirm=input, *, timing_only=False):
    phases = {3: "soft-start", 4: "dancing", 5: "returning to scan pose", 6: "final hold", 9: "complete"}

    def command(name, timeout=2):
        if bridge.call(name, timeout=timeout) is not True:
            raise RuntimeError(f"{name} refused; the dance will not be retried.")

    try:
        if bridge.call("commission_timing_only", timeout=2) is not timing_only:
            raise RuntimeError("Firmware timing-only identity does not match this controller; no sequence started.")
        preflight(bridge, camera)
        if confirm("Arm supported, camera mount secured and movement path clear; servo supply physically OFF. Type PREPARE: ") != "PREPARE":
            raise RuntimeError("Dance preparation cancelled.")
        command("commission_prepare")
        power_prompt = ("Timing audit: KEEP the servo barrel supply DISCONNECTED; no motor power is permitted. Type OPEN: "
                        if timing_only else
                        "Connect the verified 5 V / 4 A supply. The firmware keeps the servo rail off. Type OPEN: ")
        if confirm(power_prompt) != "OPEN":
            raise RuntimeError("Power confirmation cancelled.")
        command("commission_open")
        exercise_prompt = ("Timing audit: KEEP the servo barrel supply DISCONNECTED. Generate three cycles of PWM commands with the servo rail off to measure update intervals; no physical movement is expected. Type EXERCISE: "
                           if timing_only else
                           "Run three fluid M2–M5 dance cycles with eased transitions in one sequence, M1 excluded and M6 holding its scan angle, then return to the scan pose and power off. Disconnect power if strained. Type EXERCISE: ")
        if confirm(exercise_prompt) != "EXERCISE":
            raise RuntimeError("Dance cancelled.")
        deadline = time.monotonic() + 35
        command("commission_exercise", timeout=15)
        print("Motionless timing audit running; keep the servo barrel supply disconnected." if timing_only else
              "Three fluid M2–M5 dance cycles are running with eased transitions; M1 is excluded and M6 holds its scan angle.", flush=True)
        previous = None
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError("Dance exceeded 35 seconds; stopping without retry.")
            state = bridge.call("commission_state", timeout=2)
            if type(state) is not int or state not in phases:
                raise RuntimeError(f"Dance stopped or returned an unexpected state: {state!r}; no retry.")
            if state == 9:
                break
            if state != previous:
                print(f"Dance progress: {phases[state]}.", flush=True)
                previous = state
            command("commission_alive")
            time.sleep(0.2)
        if timing_only:
            stats = [bridge.call("commission_timing", metric, timeout=2) for metric in range(5)]
            if any(type(value) is not int or value < 0 for value in stats):
                raise RuntimeError("Timing audit returned invalid counters; no retry.")
            count, minimum, maximum, total, over_30 = stats
            if count == 0 or minimum > maximum or not count * minimum <= total <= count * maximum or over_30 > count:
                raise RuntimeError("Timing audit returned inconsistent or empty counters; no retry.")
            print(f"Motionless timing audit completed once; servo rail off. MCU update intervals: "
                  f"count={count}, min={minimum} ms, max={maximum} ms, total={total} ms, "
                  f"average={total / count:.2f} ms, over_30_ms={over_30}. "
                  "This measures command timing, not physical movement.", flush=True)
        else:
            print("Three-cycle fluid dance sequence completed once; scan pose reached and servo rail off. Confirm physical movement separately.", flush=True)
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
    raise SystemExit(main(run_test, heartbeat="commission_alive", seconds=300))
