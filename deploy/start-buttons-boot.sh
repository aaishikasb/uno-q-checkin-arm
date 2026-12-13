#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$(readlink -f "$0")")/.."
exec 9>.station-running.lock
flock -n -E 75 9
if [[ -e .booth-locked ]]; then
  echo 'Unresolved attendance: reconcile in Luma and use --login before restarting.'
  exit 78
fi
set -a
source .env
set +a
if [[ ${CAMERA:-} != /dev/v4l/by-id/* ]]; then
  echo 'Set CAMERA in .env to the full capture path under /dev/v4l/by-id/.'
  exit 78
fi
# Wait only for boot prerequisites, never retry an attendance operation or motor run.
for ((attempt=0; attempt<45; attempt++)); do
  if [[ -r "$CAMERA" && -S /var/run/arduino-router.sock ]] && .venv/bin/python - <<'PY'
import socket
from arduino.router_bridge import Bridge, DEFAULT_ADDRESS
b = Bridge(DEFAULT_ADDRESS)
try:
    with socket.create_connection(('luma.com', 443), timeout=2):
        pass
    assert b.connect(timeout=2)
    assert b.call('checkin_control_mode', timeout=2) == 1
except Exception:
    raise SystemExit(1)
finally:
    b.disconnect()
PY
  then
    echo 'Boot prerequisites present; starting camera, staff-session and hardware preflight.'
    exec xvfb-run --auto-servernum --server-args='-screen 0 1280x720x24 -nolisten tcp' \
      .venv/bin/python -u python/staff_station.py --buttons --arm --service --camera "$CAMERA"
  fi
  sleep 2
done
echo 'Boot prerequisites unavailable after 45 readiness attempts; motion was not started.'
exit 78
