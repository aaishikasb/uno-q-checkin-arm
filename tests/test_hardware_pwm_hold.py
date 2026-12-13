"""Reuse the M1 timing/watchdog scenarios with a checked hardware-PWM backend."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from test_commission_joint_hold import DORMANT, ENABLED, STUBS

ROOT = Path(__file__).resolve().parents[1]

HARDWARE_STUBS = STUBS.replace("#include <cassert>", "#include <cassert>\n#include <cstdint>")
start = HARDWARE_STUBS.index("struct Servo {")
end = HARDWARE_STUBS.index("struct BridgeFake {", start)
HARDWARE_STUBS = HARDWARE_STUBS[:start] + r"""
constexpr uint8_t INVALID_SERVO = 255;
int lastPulse = 0, failNextPulse = 0;
bool failAttach = false;
long map(long x, long inMin, long inMax, long outMin, long outMax) {
  return (x - inMin) * (outMax - outMin) / (inMax - inMin) + outMin;
}
struct HardwareServo {
  uint8_t attach(int pin, int low, int high) {
    assert(pin == 11 && rail == LOW && !attachedNow && low == 544 && high == 2400);
    if (failAttach) { failAttach = false; return INVALID_SERVO; }
    attachedNow = true; ++attachments; return 8;
  }
  bool attached() { return attachedNow; }
  void detach() { assert(rail == LOW && attachedNow); attachedNow = false; }
};
int _hwservo_pwm_set_pulse_us(uint8_t index, uint32_t period, uint32_t pulse) {
  assert(index == 8 && period == 20000 && attachedNow);
  if (failNextPulse) { failNextPulse = 0; return -5; }
  lastPulse = pulse;
  if (pulse == 0) { assert(rail == LOW); return 0; }
  assert(pulse >= 1472 && pulse <= 1575);
  int requestedAngle = ((pulse - 544) * 180 + 928) / 1856;
  writes.push_back({millis(), requestedAngle});
  return 0;
}
""" + HARDWARE_STUBS[end:]

FAILURES = r"""
int main() {
  setup();
  assert(SESSION_MS == 300000 && HOST_TIMEOUT_MS == 10000);
  assert(prepareJoint());
  clockUS = 121000UL * 1000; lastContact = millis();
  assert(openJoint() && state == POWER_CONFIRMED && rail == LOW);
  clockUS = 300000UL * 1000; lastContact = millis();
  assert(jointState() == STOPPED && rail == LOW && !attachedNow);
  state = IDLE; clockUS = 0;
  failAttach = true;
  assert(!prepareJoint() && pwmStatus() == -1 && state == STOPPED && !attachedNow);
  state = IDLE; pwmError = 0;
  failNextPulse = 1;
  assert(!prepareJoint() && pwmStatus() == -5 && state == STOPPED);
  assert(rail == LOW && !attachedNow && lastPulse == 0);

  state = IDLE; pwmError = 0; clockUS = 0;
  assert(prepareJoint() && openJoint() && exerciseJoint());
  assert(heartbeat());
  for (int i = 0; i < 3000; ++i) loop();
  failNextPulse = 1;
  for (int i = 0; i < 200 && state != STOPPED; ++i) loop();
  assert(state == STOPPED && pwmStatus() == -5 && rail == LOW && !attachedNow && lastPulse == 0);
  assert(!exerciseJoint());

  state = IDLE; pwmError = 0; clockUS = 0;
  assert(prepareJoint() && openJoint() && exerciseJoint());
  unsigned long lastBeat = millis();
  while (state != FINAL_HOLD) {
    if (millis() - lastBeat >= 1000) { assert(heartbeat()); lastBeat = millis(); }
    loop();
  }
  assert(heartbeat()); failNextPulse = 1; // Zero-pulse shutdown failure must not claim completion.
  for (int i = 0; i < 1100 && state != STOPPED; ++i) loop();
  assert(state == STOPPED && pwmStatus() == -5 && rail == LOW && !attachedNow);
}
"""


class HardwarePWMHoldTests(unittest.TestCase):
    def test_matching_motion_watchdogs_and_pwm_errors(self):
        compiler = shutil.which("c++")
        if not compiler:
            self.skipTest("A C++ compiler is required")
        sketch = (ROOT / "commissioning/hardware_pwm_hold/hardware_pwm_hold.ino").read_text()
        self.assertIn("PHYSICAL_SETUP_VERIFIED = false", sketch)
        self.assertNotIn("#include <Servo.h>", sketch)
        profile = (ROOT / "commissioning/hardware_pwm_hold/sketch.yaml").read_text()
        self.assertIn("Arduino_HardwareServo (0.0.1)", profile)
        self.assertNotIn("- Servo (", profile)
        self.assertNotIn("- Braccio (", profile)
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            for header in ("Arduino_RouterBridge.h", "Arduino_Modulino.h", "Arduino_HardwareServo.h", "HardwareServo_api.h"):
                (directory / header).touch()
            for enabled, scenario in ((False, DORMANT), (True, ENABLED), (True, FAILURES)):
                source = sketch.replace("PHYSICAL_SETUP_VERIFIED = false", "PHYSICAL_SETUP_VERIFIED = true") if enabled else sketch
                cpp, binary = directory / "test.cpp", directory / "test"
                cpp.write_text(HARDWARE_STUBS + source + scenario)
                subprocess.run([compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                                "-fsanitize=undefined", "-fno-sanitize-recover=all", "-I", str(directory),
                                str(cpp), "-o", str(binary)], check=True)
                subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    unittest.main()
