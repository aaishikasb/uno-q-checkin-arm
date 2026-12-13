"""Run on UNO Q Linux: USB video/QR + Luma + MCU feedback over Arduino Bridge."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import signal
import sys
import time

from checkin import BoothLocked, BrowserCheckIn, CheckIn, CheckInError, Luma, ScanGate, parse_qr
from luma_browser import LumaBrowser

ROOT = Path(__file__).resolve().parent.parent
SIGNALS = {"ready": 0, "checking": 1, "success": 2, "duplicate": 3, "error": 4}
SCAN_TIMEOUT_SECONDS = 15
AUTH_CHECK_SECONDS = 60
LOCK_FILE = ROOT / ".booth-locked"
STAFF_REQUIRED_EXIT = 78


def demo_engine(feedback):
    class DemoLuma:
        checked = False

        def guest(self, key):
            if key != "g-demo":
                raise CheckInError("Unknown demo ticket. Show the sample ticket for this test.")
            return {"id": "gst-demo", "approval_status": "approved", "event_tickets": [
                {"id": "tkt-demo", "is_captured": True,
                 "checked_in_at": "2026-01-01T00:00:00Z" if self.checked else None}]}

        def check_in(self, url):
            self.checked = True

    luma = DemoLuma()
    return CheckIn("evt-demo", luma, luma, feedback, sleep=lambda _: None)


def demo():
    engine = demo_engine(lambda status, text: print(f"DEMO [{status}] {text}"))
    qr = "https://luma.com/check-in/evt-demo?pk=g-demo"
    for payload in (qr, qr, "https://example.com/not-a-ticket"):
        engine.scan(payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="No hardware, browser or network")
    parser.add_argument("--camera-demo", action="store_true", help="Preview the camera and scan simulated tickets")
    parser.add_argument("--login", action="store_true", help="One-time interactive staff login")
    parser.add_argument("--express", action="store_true", help="Native Luma camera check-in; no API key or robot control")
    parser.add_argument("--camera", default=os.getenv("CAMERA", "0"),
                        help="Camera index or device path (prefer /dev/v4l/by-id/... on UNO Q)")
    parser.add_argument("--preview", action="store_true", help="Local display required; Q quits")
    parser.add_argument("--bridge", action="store_true")
    parser.add_argument("--arm", action="store_true", help="Enable the calibrated Braccio dance and scan motion")
    parser.add_argument("--headed", action="store_true", help="Show automated check-in browser")
    args = parser.parse_args()
    if args.express and (args.arm or args.bridge or args.login or args.demo or args.camera_demo or args.preview):
        parser.error("--express uses Luma's own camera UI and does not operate robot hardware.")
    if args.camera_demo:
        if args.arm or args.bridge or args.login or args.demo or args.headed:
            parser.error("--camera-demo only takes camera and preview options.")
        args.preview = True
    elif not args.express:
        args.bridge = args.bridge or os.getenv("USE_BRIDGE") == "1"
    if args.demo:
        if args.arm or args.bridge:
            parser.error("Demo never operates hardware; omit --arm/--bridge.")
        demo()
        return
    if args.arm and not args.bridge:
        parser.error("--arm requires --bridge.")

    bridge = None
    display = ["ready", "Show one Luma ticket QR to the camera."]
    prefix = "DEMO " if args.camera_demo else ""

    def call_bridge(method, *params, timeout=2):
        try:
            return bridge.call(method, *params, timeout=timeout)
        except Exception:
            raise CheckInError(
                "UNO Q communication failed. Check arduino-router and the firmware, then restart.") from None

    def arm_failure(context, fallback="Check distance readings and the MCU connection before restarting."):
        fault = pwm_error = None
        try:
            fault = call_bridge("checkin_fault")
        except CheckInError:
            pass
        try:
            pwm_error = call_bridge("checkin_pwm_error")
        except CheckInError:
            pass  # Older firmware exposes the fault code without the newer PWM-detail RPC.
        fault = fault if type(fault) is int else None
        pwm_error = pwm_error if type(pwm_error) is int else None
        if fault == 4 or (pwm_error is not None and pwm_error != 0):
            return CheckInError(
                f"{context} Servo PWM failure (MCU fault {fault if fault is not None else 'unavailable'}, "
                f"driver error {pwm_error if pwm_error is not None else 'unavailable'}). "
                "Keep the arm stopped; inspect the pin configuration and firmware before rebooting. "
                "This fault cannot be cleared by restarting the scanner.")
        if fault is None:
            return CheckInError(f"{context} MCU fault details are unavailable; check the router and firmware.")
        reasons = {
            1: "The MCU heartbeat expired; check the host process and router connection.",
            2: "Distance sensor I2C communication failed; check its Qwiic connection.",
            3: "Distance readings became invalid; check the target and sensor before restarting.",
        }
        reason = reasons.get(fault)
        return CheckInError(f"{context} {reason or fallback}")

    def feedback(status, message):
        if args.camera_demo and status == "success":
            message = "Demo ticket checked in on this laptop."
        display[:] = [status, message]
        print(f"{prefix}[{status}] {message}", flush=True)
        if bridge:
            try:
                if not call_bridge("checkin_signal", SIGNALS[status]):
                    raise RuntimeError("Feedback refused")
            except Exception:
                # Attendance may already be committed; do not silently retry a write.
                display[:] = ["error", "Hardware feedback lost. Stop and check the connection."]
                raise CheckInError(display[1]) from None

    writer = None
    if args.camera_demo:
        engine = demo_engine(feedback)
        display[1] = "Show demo-ticket.png to the camera. Press Q in the preview to finish."
    else:
        profile = os.getenv("LUMA_BROWSER_PROFILE", str(ROOT / ".luma-browser"))
        writer = LumaBrowser(profile, os.getenv("LUMA_CHECKIN_BUTTON", "Check In"),
                             args.headed or args.login or args.express)
        event = os.getenv("LUMA_EVENT_ID", "")
        if not re.fullmatch(r"evt-[A-Za-z0-9_-]+", event):
            parser.error("Set LUMA_EVENT_ID in the environment.")
        if args.express:
            try:
                if LOCK_FILE.exists():
                    raise BoothLocked("Verify the uncertain guest in Luma, then run --login before restarting.")
                if not Path(profile).is_dir():
                    raise BoothLocked("Run --login first to save the scanner's Luma manager session.")
                writer.open_express(event)
                print("Luma Express is open. Allow its camera prompt and select the camera in Luma. "
                      "Tickets shown to this camera can be checked in automatically. "
                      "Braccio and Modulinos are not controlled in this mode.", flush=True)
                input("Press Enter here to close the native scanner. ")
            finally:
                writer.close()
            return
        if writer.button_name != "Check In":
            parser.error('The verified Luma UI uses LUMA_CHECKIN_BUTTON="Check In" (see SETUP.md).')
        probe = None
        api_key = os.getenv("LUMA_API_KEY")
        if api_key:
            probe = os.getenv("LUMA_PREFLIGHT_QR", "")
            try:
                parse_qr(probe, event)
            except CheckInError:
                parser.error("Set LUMA_PREFLIGHT_QR to a reserved, unused ticket QR for this event (see SETUP.md).")
            engine = CheckIn(event, Luma(event, api_key), writer, feedback)
        else:
            engine = BrowserCheckIn(event, writer, feedback)
    if args.login:
        try:
            writer.start()
            writer.page.goto("https://luma.com", wait_until="domcontentloaded")
            input("Sign in as the event manager in the browser, then press Enter here. ")
            if api_key:
                engine.preflight(probe)
            else:
                writer.check_event_session(event)
            LOCK_FILE.unlink(missing_ok=True)
            print("Luma staff access verified. Booth unlocked.", flush=True)
        finally:
            writer.close()
        return

    pool = ThreadPoolExecutor(max_workers=1)
    camera = None
    pending = None
    checking_session = False
    last_heartbeat = 0
    previous_phase = None
    scan_started = None
    try:
        if args.bridge:
            from arduino.router_bridge import Bridge, DEFAULT_ADDRESS
            try:
                bridge = Bridge(os.getenv("APP_SOCKET", DEFAULT_ADDRESS))
                if not bridge.connect(timeout=5):
                    raise ConnectionError()
            except Exception:
                raise CheckInError("Cannot reach arduino-router; check APP_SOCKET and the UNO Q router service.") from None
            if not call_bridge("checkin_stop"):
                raise CheckInError("Cannot hold the arm for startup checks.")
            if not call_bridge("checkin_feedback_ready"):
                raise CheckInError("Modulino Distance, Buzzer and Pixels are required; check Qwiic wiring.")
        next_auth_check = float("inf")
        if writer is not None:
            if LOCK_FILE.exists():
                raise BoothLocked("Booth remains locked. Stop the service and run --login to verify access.")
            if not Path(profile).is_dir():
                raise BoothLocked("Run --login first to create a dedicated Luma staff browser session.")
            # Playwright startup, probes, writes and shutdown all run on this same worker.
            pool.submit(engine.preflight, probe).result()
            next_auth_check = time.monotonic() + AUTH_CHECK_SECONDS
            print("Startup authentication checks passed.", flush=True)

        import cv2
        source = int(args.camera) if args.camera.isdecimal() else args.camera
        camera = cv2.VideoCapture(source)
        if not camera.isOpened():
            hint = ("Allow camera access for the app launching Python, then rerun."
                    if sys.platform == "darwin" else "Check device permissions and the camera connection.")
            raise CheckInError(f"Could not open the selected camera. {hint}")
        camera.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        camera.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        camera.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        ok, frame = camera.read()
        if not ok or frame is None:
            raise CheckInError("Camera opened but returned no frame. Check CAMERA and the camera connection.")
        detector, gate = cv2.QRCodeDetector(), ScanGate()
        if args.arm and not call_bridge("checkin_arm_start", timeout=30):
            raise arm_failure("Arm initialization refused.", "Calibration and enabled firmware are required.")
        feedback("ready", display[1])
        while True:
            if bridge and time.monotonic() - last_heartbeat > 3:
                if not call_bridge("checkin_alive"):
                    raise CheckInError("MCU heartbeat failed; scanning stopped.")
                last_heartbeat = time.monotonic()
            ok, frame = camera.read()
            if not ok or frame is None:
                raise CheckInError("Camera disconnected; scanning stopped.")
            if pending is not None and pending.done():
                pending.result()
                pending = None
                if checking_session:
                    checking_session = False
                    scan_started = time.monotonic() if previous_phase == 2 else None
                    next_auth_check = time.monotonic() + AUTH_CHECK_SECONDS
            if pending is None and time.monotonic() >= next_auth_check:
                pending = pool.submit(engine.preflight, probe)
                checking_session = True
            phase = call_bridge("checkin_scan_state") if bridge else 2
            if phase not in (0, 1, 2, 3, 4):
                raise arm_failure("Arm stopped; resolve the hardware fault before restarting.")
            if phase != previous_phase:
                gate = ScanGate()           # no QR stability carried over from a moving camera
                scan_started = time.monotonic() if phase == 2 else None
                if phase in (0, 1, 2):
                    display[:] = ["ready", {0: "Dancing — approach the distance sensor.",
                                            1: "Returning the camera to rest…",
                                            2: "Hold one ticket QR in front of the camera."}[phase]]
                previous_phase = phase
            elif (bridge and phase == 2 and pending is None
                  and time.monotonic() - scan_started >= SCAN_TIMEOUT_SECONDS):
                feedback("error", "No readable ticket detected. Step back and try again.")
                phase = 4
            elif phase == 2 and pending is None:
                found, decoded, points, _ = detector.detectAndDecodeMulti(frame)
                # Do not process one readable code if another visible code is undecodable.
                codes = list(decoded) if found and all(decoded) else []
                if points is not None and len(points) > 1:
                    codes = ["multiple", "codes"]
                payload = gate.accept(codes, time.monotonic())
                if payload:
                    pending = pool.submit(engine.scan, payload)
            if args.preview:
                colors = {"success": (70, 220, 70), "error": (80, 80, 255),
                          "duplicate": (70, 220, 70)}
                cv2.putText(frame, prefix + display[0].upper(), (25, 40), cv2.FONT_HERSHEY_SIMPLEX,
                            1, colors.get(display[0], (255, 220, 120)), 2)
                cv2.imshow(prefix + "Braccio check-in | Q to quit", frame)
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break
            time.sleep(0.05)
    finally:
        # Stop motion before waiting for an in-flight check-in; late results cannot restart it.
        if bridge:
            try:
                bridge.call("checkin_stop", timeout=2)
            except Exception:
                pass
        if camera is not None:
            camera.release()
            if args.preview:
                cv2.destroyAllWindows()
        # Playwright must be closed on the same worker that created it.
        try:
            if writer is not None:
                pool.submit(writer.close).result()
        except Exception:
            print("Browser cleanup failed; booth remains stopped.", file=sys.stderr)
        finally:
            pool.shutdown(wait=True)
            if bridge:
                try:
                    bridge.disconnect()
                except Exception:
                    print("Bridge disconnect failed; MCU watchdog will hold the arm.", file=sys.stderr)
        # A late staff lock must survive camera failures and operator shutdown.
        if pending is not None:
            try:
                pending.result()
            except BoothLocked:
                raise
            except Exception:
                pass


def run():
    try:
        main()
    except KeyboardInterrupt:
        return 0
    except BoothLocked as exc:
        try:
            fd = os.open(LOCK_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as file:
                file.write(f"{exc}\n")
        except FileExistsError:
            pass
        except OSError:
            print("Could not persist booth lock; fix storage permissions before restarting.", file=sys.stderr)
        print(f"BOOTH LOCKED: {exc} Stop the service, fix access and run --login.", file=sys.stderr)
        return STAFF_REQUIRED_EXIT
    except CheckInError as exc:
        print(str(exc), file=sys.stderr)
        return STAFF_REQUIRED_EXIT
    return 0


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: signal.raise_signal(signal.SIGINT))
    raise SystemExit(run())
