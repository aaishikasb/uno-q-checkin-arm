"""Compile and exercise the real commissioning sketch with simulated hardware."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

STUBS = r"""
#include <cassert>
#include <vector>
unsigned long clockUS = 0;
unsigned long millis() { return clockUS / 1000; }
void delay(int ms) { clockUS += ms * 1000; }
void delayMicroseconds(int us) { clockUS += us; }
constexpr int OUTPUT = 1, LOW = 0, HIGH = 1;
int rail = LOW, attachedCount = 0;
std::vector<int> attachments, writes;
bool allowed(int pin) { return pin == 11 || pin == 10 || pin == 9 || pin == 6 || pin == 5; }
void pinMode(int pin, int mode) { assert((pin == 12 || pin == 3 || allowed(pin)) && mode == OUTPUT); }
void digitalWrite(int pin, int value) {
  assert(pin == 12 || pin == 3 || allowed(pin));
  if (pin == 12) { if (value == HIGH) assert(attachedCount == 1); rail = value; }
  else assert(value == LOW && rail == LOW);
}
int Wire1;
struct ModulinoFake { void begin(int&) {} } Modulino;
struct ModulinoDistance { bool begin() { return true; } };
struct ModulinoBuzzer { bool begin() { return true; } };
struct ModulinoPixels { bool begin() { return true; } };
struct Servo {
  bool isAttached = false;
  void attach(int pin) {
    assert(allowed(pin) && rail == LOW && attachedCount == 0);
    ++attachedCount; isAttached = true; attachments.push_back(pin);
  }
  bool attached() { return isAttached; }
  void detach() { assert(rail == LOW && attachedCount == 1); --attachedCount; isAttached = false; }
  void write(int angle) { assert(isAttached && angle >= 90 && angle <= 95); writes.push_back(angle); }
};
struct BridgeFake {
  void begin() {}
  template<typename F> void provide_safe(const char*, F) {}
} Bridge;
"""

DORMANT = r"""
int main() {
  setup();
  assert(!commissioningEnabled() && moduleMask() == 7 && jointState() == 0);
  assert(!prepareJoints() && !openJoints() && !heartbeat());
  for (int i = -1; i <= 6; ++i) assert(!exerciseJoint(i));
  delay(200000); loop();
  assert(attachments.empty() && writes.empty() && rail == LOW && attachedCount == 0);
}
"""

ENABLED = r"""
void reboot() {
  stopJoints(); state = 0; nextJoint = 1; selectedPin = -1; clockUS = 0;
  attachments.clear(); writes.clear(); setup();
}
void start() { assert(prepareJoints() && openJoints()); }
int main() {
  setup();
  assert(commissioningEnabled() && !openJoints() && !exerciseJoint(1));
  presence = 3; assert(!prepareJoints());
  presence = 7; assert(prepareJoints() && state == 1 && rail == LOW);
  assert(!prepareJoints() && !exerciseJoint(1) && attachments.empty());
  assert(openJoints() && state == 2 && rail == LOW && attachments.empty());
  assert(!openJoints() && !exerciseJoint(0) && !exerciseJoint(2) && !exerciseJoint(6));
  for (int ordinal = 1; ordinal <= 5; ++ordinal) {
    assert(exerciseJoint(ordinal));
    assert(!exerciseJoint(ordinal)); // A duplicate delivery never repeats movement.
    assert(attachedCount == 0 && rail == LOW && attachments.size() == (unsigned)ordinal);
  }
  assert((attachments == std::vector<int>{11,10,9,6,5}));
  const std::vector<int> expected{90,91,92,93,94,95,94,93,92,91,90};
  assert(writes.size() == 5 * expected.size());
  for (unsigned i = 0; i < writes.size(); ++i) assert(writes[i] == expected[i % expected.size()]);
  assert(state == 3 && !prepareJoints() && !openJoints() && !heartbeat());

  reboot(); start(); assert(stopJoints());
  assert(!exerciseJoint(1) && !prepareJoints() && attachments.empty());
  reboot(); start(); delay(HOST_TIMEOUT_MS); // RPC entry must expire even before loop runs.
  assert(!exerciseJoint(1) && state == 3 && attachments.empty());
  reboot(); assert(prepareJoints()); delay(HOST_TIMEOUT_MS); loop();
  assert(state == 3 && rail == LOW && !heartbeat());

  reboot(); start();
  // Heartbeats cannot extend the cumulative session; expiry also stops a callback.
  clockUS = (SESSION_MS - 500) * 1000;
  lastContact = millis();
  assert(!exerciseJoint(1));
  assert(state == 3 && rail == LOW && attachedCount == 0 && nextJoint == 2);
  assert(!exerciseJoint(1) && !exerciseJoint(2) && attachments.size() == 1);

  reboot(); start(); presence = 3;
  assert(!exerciseJoint(1) && attachments.empty() && rail == LOW);
}
"""


class JointFirmwareTests(unittest.TestCase):
    def test_dormant_ordered_single_joint_cycles_and_deadlines(self):
        compiler = shutil.which("c++")
        if not compiler:
            self.skipTest("A C++ compiler is required")
        sketch = (ROOT / "commissioning/joints/joints.ino").read_text()
        self.assertIn("constexpr bool PHYSICAL_SETUP_VERIFIED = false;", sketch)
        self.assertNotIn("Braccio.begin", sketch)
        self.assertIn("constexpr bool ARM_CALIBRATED = false;", (ROOT / "sketch/sketch.ino").read_text())
        profile = (ROOT / "commissioning/joints/sketch.yaml").read_text()
        self.assertIn("arduino:zephyr (1.1.0)", profile)
        self.assertIn("Servo (1.3.0)", profile)  # preserve this historical software-PWM comparison
        self.assertNotIn("Arduino_HardwareServo", profile)
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            for header in ("Arduino_RouterBridge.h", "Arduino_Modulino.h", "Servo.h"):
                (directory / header).touch()
            for enabled, scenario in ((False, DORMANT), (True, ENABLED)):
                source = sketch.replace("PHYSICAL_SETUP_VERIFIED = false", "PHYSICAL_SETUP_VERIFIED = true") if enabled else sketch
                cpp, binary = directory / "test.cpp", directory / "test"
                cpp.write_text(STUBS + source + scenario)
                subprocess.run([compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                                "-fsanitize=undefined", "-fno-sanitize-recover=all", "-I", str(directory),
                                str(cpp), "-o", str(binary)], check=True)
                subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    unittest.main()
