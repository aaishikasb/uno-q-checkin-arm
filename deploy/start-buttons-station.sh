#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$(readlink -f "$0")")/.."

# Hold this descriptor until the controller exits; never run two launchers together.
exec 9>.station-running.lock
if ! flock -n 9; then
  echo 'The station is already running. Use Stop Braccio Station to stop the boot service, or Q in its existing terminal.'
  read -r -p 'Press Enter to close. ' _
  exit 1
fi
if [[ -e .booth-locked ]]; then
  echo 'Unresolved scan: verify attendance in Luma, then run python/main.py --login using the project environment before restarting.'
  read -r -p 'Press Enter to close. ' _
  exit 1
fi
set -a
source .env
set +a
if [[ ${CAMERA:-} != /dev/v4l/by-id/* || ! -r "$CAMERA" || -z "${DISPLAY:-}" ]]; then
  echo 'Connect the camera, set CAMERA in .env to its full path under /dev/v4l/by-id/ and launch from the UNO Q desktop.'
  read -r -p 'Press Enter to close. ' _
  exit 1
fi
echo 'A: park and scan | C: resume dance | B: replay last result'
echo 'Q then Enter: stop and hold. Unplug barrel power afterward.'
echo 'Secure the arm, empty the gripper, keep the camera off-arm, clear the sweep and connect barrel power.'
read -r -p 'Type START to begin motion, or press Enter to cancel: ' answer
[[ "$answer" == START ]] || exit 0
[[ ! -f .station-last.log ]] || mv -f .station-last.log .station-previous.log
set +e
.venv/bin/python -u python/staff_station.py --buttons --arm --camera "$CAMERA" 2>&1 | tee .station-last.log
status=${PIPESTATUS[0]}
set -e
echo "Station exited ($status). Unplug barrel power. No automatic restart."
read -r -p 'Press Enter to close. ' _
exit "$status"
