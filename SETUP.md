# Set up the check-in arm

Use the UNO Q desktop with internet access, a Luma event-manager account and one USB webcam connected through a powered USB-C hub. Keep the camera fixed off the arm.

**Unplug servo power before wiring or uploading firmware.** Support the arm whenever it can lose holding torque.

## 1. Prepare the board

With both supplies disconnected, secure the Braccio and fit the V4 shield. Chain Modulino Buttons, Buzzer and Pixels to the UNO Q’s Qwiic port. Verify the shield cannot backfeed the board. Leave the [5 V / 4 A servo supply](https://store.arduino.cc/products/tinkerkit-braccio-robot) unplugged and power the UNO Q.

Use Python 3.10 or newer. The launchers expect `~/uno-q-braccio`. Skip the clone if the checkout already exists.

```sh
sudo apt update
sudo apt install git python3-venv chromium libgl1 libglib2.0-0 v4l-utils
git clone https://github.com/aaishikasb/uno-q-checkin-arm.git ~/uno-q-braccio
cd ~/uno-q-braccio
python3 -m venv .venv
.venv/bin/python -m pip install -r python/requirements.txt
test -e .env || cp .env.example .env
chmod 600 .env
ls -l /dev/v4l/by-id/
```

Check that `arduino-router` is running and `id -nG` includes `video` and `arduino-router`. If needed, run `sudo usermod -aG video,arduino-router "$USER"`, sign out and back in, then return to the project directory.

## 2. Configure Luma and the camera

Edit your private `.env` using [the example](.env.example).

- Set `LUMA_EVENT_ID` to the `evt-…` ID in the event management URL.
- Set `CAMERA` to the full capture path under `/dev/v4l/by-id/`, usually ending in `-video-index0`.
- Uncomment `CHROMIUM_EXECUTABLE=/usr/bin/chromium`. Leave the API settings and `USE_BRIDGE` unset.

Use the same board account throughout. Repeat the first three commands in each new terminal and after editing `.env`.

```sh
set -a
. ./.env
set +a
.venv/bin/python python/hardware_test.py --camera-only --camera "$CAMERA"
.venv/bin/python python/main.py --login
```

If the camera fails, close other camera apps and check the device path. Sign in as the event manager, then press Enter in the terminal. Keep `.env` and `.luma-browser/` private.

**Express automatically checks in real tickets.** Keep QR codes out of view while granting camera access. Run the following command, select the USB camera in Luma and press Enter in the terminal to close it.

```sh
.venv/bin/python python/main.py --express
```

For camera-only check-in, use Express and stop here.

## 3. Load the Buttons firmware

Create or open a station app in Arduino App Lab. Copy these files into the app, leaving the standalone checkout unchanged.

| App file | Contents |
| --- | --- |
| `sketch/sketch.ino` | Put `#define BRACCIO_BUTTON_STATION 1` above the [full sketch](sketch/sketch.ino). Keep `ARM_CALIBRATED = false`. |
| `sketch/sketch.yaml` | [Buttons profile](commissioning/buttons/sketch.yaml) |
| `python/main.py` | [App Lab companion](deploy/applab-companion.py) |

Build with `arduino:zephyr:unoq:wait_linux_boot=app`. On the build machine, apply the callback fix to the installed Arduino_RPClite 0.3.1 header. Replace the example path with the one used by this build.

```sh
python3 tools/patch_rpclite.py /path/to/Arduino_RPClite/src/server.h
```

If the hash check fails, verify the library version and path. Rebuild and run the app. Leave the companion running while you use the controller in a separate desktop terminal.

## 4. Run without motion

Keep the barrel unplugged. Release all buttons and run one controller at a time. Use a designated registration because **this changes real attendance**.

```sh
.venv/bin/python python/staff_station.py --buttons --camera "$CAMERA"
```

Wait for `STATION READY`. The controller checks the firmware, all three Modulinos, staff access and a fresh camera frame.

| Control | Action |
| --- | --- |
| **A** | Park and scan. Show one ticket when `LUMA SCANNING` appears. |
| **B** | Replay the last confirmed cue. This button cannot stop the arm. |
| **C** | Remove the ticket, wait 2.5 seconds after feedback, check the path is clear and press to resume. |
| **Q** then Enter | Stop the manual controller. |

Green with one beep means a new check-in. Amber with two beeps means a duplicate. If attendance is unclear, [stop and reconcile](#recovery) before scanning again.

## 5. Enable motion

Keep M1 disabled, the gripper empty and the camera off the arm. Check cable slack and clearance from the resting position through `SCAN_POSE`, all `DANCE_OFFSETS` and the return to park. Keep the power disconnect within reach.

1. Stop the controller. In a separate App Lab app, use [dance.ino](commissioning/dance/dance.ino), [its profile](commissioning/dance/sketch.yaml) and the same companion. Copy the Buttons sketch into its sketch directory as `production_sketch.h`, retaining the Buttons define and `ARM_CALIBRATED=false`.
2. After the physical checks, set `PHYSICAL_SETUP_VERIFIED=true` only in the rehearsal app. Upload with servo power disconnected. Run `.venv/bin/python python/commission_dance.py` on a trusted network.
3. Follow the host prompts. Send each stage separately as the plain-text body of a POST to `http://127.0.0.1:8099/stage` with the printed token in the `Authorization: Bearer <token>` header. Send `PREPARE` with the barrel unplugged, `OPEN` after connecting power when prompted and `EXERCISE` only with the sweep clear. Never retry an uncertain command.
4. Watch startup, three dance cycles and parking. Disconnect power immediately if the arm stalls, strains or moves unexpectedly. Support the arm at power-off.
5. Only after verifying the actual mount, unplug the barrel and set `ARM_CALIBRATED=true` in the target **station app**. Rebuild and run that app. Leave the repository default false.

Run `./deploy/start-buttons-station.sh` on the UNO Q desktop. Clear the sweep, connect barrel power when prompted and type **START**. To stop, type **Q** then Enter. The servos keep holding until you support the arm and unplug barrel power.

## Recovery

Stop the controller or service and disconnect servo power with the arm supported. Check uncertain attendance directly in Luma before rescanning. Leave `.booth-locked` intact. Resolve the issue and repeat `--login` to unlock the station. For MCU fault 4, inspect the PWM driver error and firmware before rebooting. Restarting the scanner cannot clear it.

<details>
<summary>Optional startup at boot</summary>

**The arm can move on boot without a login or START prompt.** Stop the manual launcher first. Only enable this after supervised operation. Keep the sweep clear. Replace `user:your-station-id` with the calibrated App Lab app ID.

```sh
sudo apt install xvfb xauth
arduino-app-cli properties set default user:your-station-id
loginctl enable-linger "$USER"
mkdir -p ~/.config/systemd/user
install -m 644 deploy/braccio-native-station.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable braccio-native-station.service
```

The service starts at the next boot. Use `systemctl --user stop braccio-native-station.service` to stop it or `systemctl --user disable --now braccio-native-station.service` to disable automatic motion.

</details>

<details>
<summary>Distance and custom scanner settings</summary>

For Distance, replace Buttons with Modulino Distance, omit the Buttons define and use the [default profile](sketch/sketch.yaml). With servo power disconnected, run `.venv/bin/python python/hardware_test.py --camera "$CAMERA"`. Keep a measurable background 500–600 mm away. Approach within 300 mm and step beyond 450 mm to re-arm. Run `staff_station.py` without `--buttons`. Read the native Luma result before entering `CHECKED`, `DUPLICATE` or `REJECTED`.

For the custom single-ticket scanner, set a calendar-scoped `LUMA_API_KEY` and reserve an approved, unused registration’s full QR URL as `LUMA_PREFLIGHT_QR`. Keep `LUMA_CHECKIN_BUTTON='Check In'`. Reload `.env`, repeat `--login` and run `.venv/bin/python python/main.py --bridge --headed --preview` with Distance firmware. Never run the API system service alongside the native station.

</details>
