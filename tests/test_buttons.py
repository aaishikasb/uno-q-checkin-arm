"""Exercise the actual Buttons station with fake hardware; never energize servos."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from test_firmware import ROOT, STUBS


BUTTON_WIRE = r"""
struct WireFake {
  bool connected = true;
  uint8_t pressed = 0;
  int offset = 0, corrupt = -1;
  void beginTransmission(int) { assert(false); } // Distance must never be polled.
  int endTransmission(bool = true) { return connected ? 0 : 1; }
  size_t write(const uint8_t*, size_t) { assert(false); return 0; }
  int requestFrom(uint8_t address, uint8_t count) {
    assert(address == 0x7C && count == 4);
    offset = 0;
    return connected ? count : 0;
  }
  int read() {
    if (offset++ == 0) return 0;
    if (corrupt >= 0) return corrupt;
    return (pressed >> (offset - 2)) & 1;
  }
} Wire1;
struct ModulinoButtons {
  bool begin() { return true; }
  uint8_t getAddress() { return 0x7C; }
};
"""

SCENARIO = r"""
void advance(int ms, bool contact = true) {
  for (int elapsed = 0; elapsed < ms; elapsed += 10) {
    if (contact) heartbeat();
    loop();
  }
}
void press(uint8_t mask, int ms = 70) { Wire1.pressed = mask; advance(ms); }
void quiet() {
  assert(rail == LOW && !motionEnabled && attachedPins.empty() && pulseCalls.empty());
}
void ready() {
  assert(signalResult(0));
  press(0);
  assert(active && phase == 0 && buttonsReleased);
}
int main() {
  forbidRailHigh = true;
  setup();
  assert(controlMode() == 1 && feedbackReady() && moduleMask() == 7);
  assert(!startArm());
  quiet();

  // B does nothing before any confirmed attendance, including when held at startup.
  Wire1.pressed = 2;
  assert(signalResult(0));
  advance(200);
  assert(active && phase == 0 && replaySignal == -1 && lastConfirmedSignal == -1);
  press(0);
  press(2);
  assert(active && phase == 0 && buzzer.notes.empty());

  // A held across startup cannot initiate scanning; brief contact bounce is ignored.
  Wire1.pressed = 1;
  assert(signalResult(0));
  advance(200);
  assert(phase == 0 && !buttonsReleased);
  press(0);
  press(1, 30);
  press(0);
  assert(phase == 0);
  press(1);
  assert(phase == 1);
  advance(SETTLE_MS - 100);
  assert(phase == 1);
  advance(150);
  assert(scanState() == 2); // No valid Distance reading is needed in Buttons mode.
  assert(signalResult(1) && phase == 3);

  // C held before a result cannot resume later. Result dwell never resumes by itself.
  press(4);
  assert(phase == 3);
  assert(signalResult(2) && phase == 4);
  advance(RESULT_MS + 200);
  assert(phase == 4 && buzzer.notes.size() == 1 && buzzer.notes[0] == 1047);
  for (auto& pixel : pixels.rgb) assert(pixel[0] == 0 && pixel[1] == 255 && pixel[2] == 0);
  press(0);
  press(4);
  assert(phase == 0 && currentSignal == 0);
  quiet();

  // Replay success during the dance phase without stopping, rearming or changing its clock.
  press(0);
  auto cueTime = lastSignal;
  press(2);
  advance(700);
  assert(active && phase == 0 && currentSignal == 0 && lastSignal == cueTime);
  assert(replaySignal == 2 && buzzer.notes.size() == 2);
  for (auto& pixel : pixels.rgb) assert(pixel[0] == 0 && pixel[1] == 255 && pixel[2] == 0);
  advance(RESULT_MS);
  assert(replaySignal == -1 && phase == 0 && buzzer.notes.size() == 2); // Held B never repeats.
  quiet();

  // A second scan does not inherit a held C or a pre-dwell resume request.
  press(0);
  press(1);
  advance(SETTLE_MS + 100);
  assert(scanState() == 2 && signalResult(1));
  press(0);
  assert(signalResult(3));
  press(4);
  advance(RESULT_MS + 100);
  assert(phase == 4 && buzzer.notes.size() == 4);
  assert(buzzer.notes[2] == 1047 && buzzer.notes[3] == 1047);
  for (auto& pixel : pixels.rgb) assert(pixel[0] == 255 && pixel[1] == 100 && pixel[2] == 0);
  press(0);
  press(4);
  assert(phase == 0);

  // Duplicate replay has its distinct cue; A cancels the overlay before scanning.
  press(0);
  press(2);
  advance(700);
  assert(active && phase == 0 && replaySignal == 3 && buzzer.notes.size() == 6);
  for (auto& pixel : pixels.rgb) assert(pixel[0] == 255 && pixel[1] == 100 && pixel[2] == 0);
  press(0);
  press(1);
  assert(phase == 1 && replaySignal == -1);
  press(0);
  press(2);
  assert(phase == 1 && replaySignal == -1); // B cannot replay a prior attendee while parking.
  advance(SETTLE_MS + 100);
  assert(signalResult(1));
  press(0);
  press(2);
  assert(phase == 3 && replaySignal == -1 && buzzer.notes.size() == 6);

  // Rejected attendance is stored only from checking; replay in result phase does not rearm.
  assert(signalResult(4) && lastConfirmedSignal == 4);
  advance(RESULT_MS + 100);
  assert(phase == 4 && replaySignal == -1 && buzzer.notes.size() == 9); // Held B remains ignored.
  press(0);
  cueTime = lastSignal;
  press(2);
  advance(1000);
  assert(phase == 4 && currentSignal == 4 && replaySignal == 4 && lastSignal == cueTime);
  assert(buzzer.notes.size() == 12);
  for (int i = 9; i < 12; ++i) assert(buzzer.notes[i] == 220);
  advance(RESULT_MS);
  assert(phase == 4 && currentSignal == 4 && replaySignal == -1 && buzzer.notes.size() == 12);
  press(0);
  press(2);
  auto beforeDelayedLoop = buzzer.notes.size();
  delay(RESULT_MS + 10);
  heartbeat(); loop();
  assert(phase == 4 && replaySignal == -1 && buzzer.notes.size() == beforeDelayedLoop);
  quiet();

  // Stop/error feedback is never stored as an attendee result.
  press(0);
  press(4);
  press(0);
  press(1);
  advance(SETTLE_MS + 100);
  assert(signalResult(1) && signalResult(2) && lastConfirmedSignal == 2);
  stopScanner();
  assert(lastConfirmedSignal == 2);
  ready();
  assert(signalResult(4) && lastConfirmedSignal == 2); // Non-checking failure is not a rejection result.
  quiet();

  // Input disconnection, malformed packets and missing host heartbeats stop the station.
  ready();
  Wire1.connected = false;
  advance(20);
  assert(!active && phase == -1 && faultReason() == DISTANCE_I2C_FAILURE);
  Wire1.connected = true;
  ready();
  Wire1.corrupt = 2;
  advance(20);
  assert(!active && phase == -1 && faultReason() == DISTANCE_I2C_FAILURE);
  Wire1.corrupt = -1;
  ready();
  advance(10100, false);
  assert(!active && phase == -1 && faultReason() == HEARTBEAT_TIMEOUT);
  quiet();
}
"""

DANCING_REPLAY = r"""
void advance(int ms) {
  for (int elapsed = 0; elapsed < ms; elapsed += 10) { heartbeat(); loop(); }
}
void press(uint8_t mask, int ms = 70) { Wire1.pressed = mask; advance(ms); }
int main() {
  setup();
  assert(startArm()); // Calibrated only inside this fake-hardware build.
  assert(signalResult(0));
  press(0);
  press(1);
  advance(2500);
  assert(scanState() == 2 && signalResult(1) && signalResult(2));
  advance(RESULT_MS + 100);
  press(0);
  press(4);
  assert(phase == 0 && motionEnabled);
  press(0);
  auto pulseCount = pulseCalls.size();
  auto signalTime = lastSignal;
  press(2);
  advance(900);
  assert(phase == 0 && motionEnabled && active && replaySignal == 2 && lastSignal == signalTime);
  assert(pulseCalls.size() > pulseCount + 20); // Servo stepping continues throughout the feedback overlay.
  auto elapsedBeforeExpiry = transitionElapsed;
  advance(RESULT_MS);
  assert(phase == 0 && motionEnabled && replaySignal == -1 && currentSignal == 0);
  assert(danceFrame > 0 || transitionElapsed != elapsedBeforeExpiry);
  bool rainbow = false;
  for (int i = 1; i < 8; ++i)
    for (int channel = 0; channel < 3; ++channel)
      rainbow = rainbow || pixels.rgb[i][channel] != pixels.rgb[0][channel];
  assert(rainbow);
}
"""


class ButtonsFirmwareTests(unittest.TestCase):
    def test_buttons_require_fresh_presses_and_fail_closed_without_servo_output(self):
        compiler = shutil.which("c++")
        if not compiler:
            self.skipTest("A C++ compiler is required for the firmware simulation")
        before, rest = STUBS.split("struct WireFake {", 1)
        _, after = rest.split("} Wire1;", 1)
        stubs = before + BUTTON_WIRE + after
        # A Distance.begin() attempt is a test failure even if its value is ignored.
        start = stubs.index("struct ModulinoDistance {")
        end = stubs.index("};", start) + 2
        stubs = stubs[:start] + stubs[start:end].replace(
            "bool begin() { return true; }", "bool begin() { assert(false); return false; }") + stubs[end:]
        sketch = (ROOT / "sketch/sketch.ino").read_text()
        self.assertIn("ARM_CALIBRATED = false", sketch)
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            for header in ("Arduino_RouterBridge.h", "Arduino_Modulino.h",
                           "Arduino_HardwareServo.h", "HardwareServo_api.h"):
                (directory / header).touch()
            source, binary = directory / "buttons.cpp", directory / "buttons"
            for calibrated, scenario in ((False, SCENARIO), (True, DANCING_REPLAY)):
                actual = sketch.replace("ARM_CALIBRATED = false", "ARM_CALIBRATED = true") if calibrated else sketch
                source.write_text("#define BRACCIO_BUTTON_STATION 1\n" + stubs + actual + scenario)
                subprocess.run([compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                                "-fsanitize=undefined", "-fno-sanitize-recover=all", "-I", str(directory),
                                str(source), "-o", str(binary)], check=True)
                subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    unittest.main()
