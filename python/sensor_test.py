"""Thirty-second stationary Distance log; requires the separate sensors sketch."""

import json
import os
import time

FIELDS = ("module_mask", "distance_mm", "distance_i2c", "distance_model", "distance_raw_status",
          "distance_signal_kcps", "distance_ambient_kcps", "distance_threshold_kcps")


def capture(bridge):
    if bridge.call("checkin_distance_capture", timeout=2) is not True:
        raise RuntimeError("Sensor snapshot refused; verify the stationary sensors firmware.")
    return {name: bridge.call(f"checkin_{name}", timeout=2) for name in FIELDS}


def log_distance(bridge):
    start = time.monotonic()
    total = valid = 0
    modules_ok = True
    while time.monotonic() - start < 30:
        sample = capture(bridge)
        total += 1
        valid += sample["distance_mm"] >= 0 and sample["distance_i2c"] == 0
        modules_ok = modules_ok and sample["module_mask"] == 7
        print(json.dumps({"elapsed_s": round(time.monotonic() - start, 1), **sample}), flush=True)
        time.sleep(1)
    print(f"Sensor log complete: {valid}/{total} sampled ranges valid. "
          "Invalid ranges were logged without restarting the sensor or enabling motion.", flush=True)
    return modules_ok and valid > 0


def main():
    print("STATIONARY ONLY: all servo signals and D12 power control stay LOW. "
          "No motor or check-in command exists in this sketch.", flush=True)
    from arduino.router_bridge import Bridge, DEFAULT_ADDRESS
    bridge = Bridge(os.getenv("APP_SOCKET", DEFAULT_ADDRESS))
    try:
        if not bridge.connect(timeout=5):
            raise RuntimeError("Cannot reach arduino-router.")
        return 0 if log_distance(bridge) else 1
    except (Exception, KeyboardInterrupt) as error:
        print(f"SENSOR DIAGNOSTIC STOPPED: {error}", flush=True)
        return 1
    finally:
        bridge.disconnect()


if __name__ == "__main__":
    raise SystemExit(main())
