# UNO Q Check-in Arm

Read [SETUP.md](SETUP.md) before hardware or deployment changes. Python runs on UNO Q Linux outside App Lab. The MCU controls the arm, Modulinos and watchdog.

## Commands

Run `uv sync --locked` from the root for local development. The board still uses Python 3.10+ and `python/requirements.txt` (see SETUP.md). Refresh both requirements files with the uv export commands in their headers. Keep App Lab’s GStreamer-enabled OpenCV.

```sh
env -u USE_BRIDGE .venv/bin/python python/main.py --demo
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest discover -s tests -v
arduino-cli compile --profile default sketch
```

Firmware simulations need C++17 and UndefinedBehaviorSanitizer. For browser fixtures, set `RUN_BROWSER_TEST=1` and install Playwright Chromium or set `CHROMIUM_EXECUTABLE`. Launcher checks require Linux and `flock`. Keep simulated and physical verification separate.

## Constraints

- Match `staff_station.py --buttons` to `BRACCIO_BUTTON_STATION=1`. The default sketch uses Distance. Keep the production and Buttons profiles aligned and diagnostic profiles independent.
- Keep `ARM_CALIBRATED=false` in source, M1 disabled and M6 fixed. Require all three Modulinos and a fresh frame before motion. Preserve the watchdog, checked PWM calls and fault 4 across cleanup and scanner restarts.
- For separate commissioning sketches, leave `PHYSICAL_SETUP_VERIFIED=false` in source. Disconnect both supplies before rewiring. Isolate M1–M5 for gripper work. Support unpowered joints and allow for full initial travel. Keep the barrel unplugged for uploads, sensor diagnostics and timing-only runs.
- Native Luma writes attendance. Accept only fresh success or duplicate notifications in Buttons mode. The custom scanner requires current API ticket eligibility and read-back. Never retry uncertain writes or bypass `.booth-locked`.
- Keep credentials, browser sessions and station logs private. Preserve the shared launcher lock. Never run two controllers or automatically restart the native service.
- Use one App Lab build at a time in the same app directory with matching settings. ZIP import creates another app. Verify saved source by comparing an export with the intended build. The standalone checkout is separate.
