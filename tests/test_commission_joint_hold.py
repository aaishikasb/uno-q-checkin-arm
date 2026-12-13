"""M1 diagnostic checks with simulated GPIO, time and Bridge; no hardware touched."""

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
import commission_joint_hold


STUBS = r"""
#include <cassert>
#include <vector>
#include <utility>
unsigned long clockUS = 0;
unsigned long millis() { return clockUS / 1000; }
void delay(int ms) { clockUS += ms * 1000; }
void delayMicroseconds(int us) { clockUS += us; }
constexpr int OUTPUT = 1, LOW = 0, HIGH = 1;
int rail = LOW, attachments = 0;
bool attachedNow = false;
std::vector<std::pair<unsigned long, int>> writes;
bool allowed(int pin) { return pin == 11 || pin == 10 || pin == 9 || pin == 6 || pin == 5 || pin == 3; }
void pinMode(int pin, int mode) { assert((pin == 12 || allowed(pin)) && mode == OUTPUT); }
void digitalWrite(int pin, int value) {
  assert(pin == 12 || allowed(pin));
  if (pin == 12) { if (value == HIGH) assert(attachedNow); rail = value; }
  else assert(value == LOW && rail == LOW);
}
int Wire1;
struct ModulinoFake { void begin(int&) {} } Modulino;
struct ModulinoDistance { bool begin() { return true; } };
struct ModulinoBuzzer { bool begin() { return true; } };
struct ModulinoPixels { bool begin() { return true; } };
struct Servo {
  void attach(int pin) { assert(pin == 11 && rail == LOW && !attachedNow); attachedNow = true; ++attachments; }
  bool attached() { return attachedNow; }
  void detach() { assert(rail == LOW && attachedNow); attachedNow = false; }
  void write(int angle) { assert(attachedNow && angle >= 90 && angle <= 100); writes.push_back({millis(), angle}); }
};
struct BridgeFake {
  void begin() {}
  template<typename F> void provide_safe(const char*, F) {}
} Bridge;
"""

DORMANT = r"""
int main() {
  setup();
  assert(!commissioningEnabled() && moduleMask() == 7 && jointState() == IDLE);
  assert(!prepareJoint() && !openJoint() && !exerciseJoint() && !heartbeat());
  delay(200000); loop();
  assert(attachments == 0 && writes.empty() && rail == LOW);
}
"""

ENABLED = r"""
void reboot() {
  stopJoint(); state = IDLE; clockUS = 0; attachments = 0; writes.clear(); setup();
}
void start() { assert(prepareJoint() && openJoint()); }
void tickWithContact(unsigned long duration) {
  unsigned long end = millis() + duration, lastBeat = millis();
  while (millis() < end && state != COMPLETE && state != STOPPED) {
    if (millis() - lastBeat >= 1000) { assert(heartbeat()); lastBeat = millis(); }
    loop();
  }
}
int main() {
  setup();
  assert(commissioningEnabled() && !openJoint() && !exerciseJoint());
  presence = 3; assert(!prepareJoint() && attachments == 0);
  presence = 7; assert(prepareJoint() && rail == LOW && attachedNow);
  assert(!prepareJoint() && !exerciseJoint());
  assert(openJoint() && rail == LOW && !openJoint());
  assert(exerciseJoint() && state == REFERENCE_HOLD && rail == HIGH);
  unsigned long fullRailAt = millis();
  assert(fullRailAt >= 6000 && fullRailAt < 6002);
  assert(!exerciseJoint() && attachments == 1 && writes.size() == 1);
  assert(heartbeat());
  tickWithContact(3000);
  assert(writes.size() == 1 && rail == HIGH); // No jog during the three-second hold.
  tickWithContact(5000);
  assert(state == COMPLETE && rail == LOW && !attachedNow && attachments == 1);
  assert(millis() - fullRailAt >= 7000 && millis() - fullRailAt < 7010);
  assert(writes.size() == 21);
  assert(writes[1].first - fullRailAt >= 3100);
  for (int i = 0; i <= 10; ++i) assert(writes[i].second == 90 + i);
  for (int i = 11; i <= 20; ++i) assert(writes[i].second == 110 - i);
  assert(writes[11].first - writes[10].first >= 1100);
  assert(millis() - writes.back().first >= 1000);
  assert(stopJoint() && state == COMPLETE && !prepareJoint() && !exerciseJoint());

  reboot(); start(); assert(exerciseJoint());
  delay(HOST_TIMEOUT_MS - millis()); // No heartbeat after the command began.
  assert(jointState() == STOPPED && rail == LOW && !attachedNow);
  assert(!heartbeat() && !exerciseJoint());

  reboot(); start(); assert(exerciseJoint()); assert(heartbeat());
  tickWithContact(3300); assert(writes.size() > 1);
  assert(stopJoint() && state == STOPPED && !attachedNow && rail == LOW);
  auto count = writes.size(); tickWithContact(10000);
  assert(writes.size() == count && !exerciseJoint());

  reboot(); start();
  clockUS = (SESSION_MS - 500) * 1000; lastContact = millis();
  assert(!exerciseJoint() && state == STOPPED && rail == LOW && !attachedNow);

  reboot(); assert(prepareJoint()); delay(HOST_TIMEOUT_MS); loop();
  assert(state == STOPPED && !openJoint() && rail == LOW);
}
"""


class JointHoldTests(unittest.TestCase):
    def test_real_sketch_hold_timing_one_shot_and_shutdown(self):
        compiler = shutil.which("c++")
        if not compiler:
            self.skipTest("A C++ compiler is required")
        sketch = (ROOT / "commissioning/joint_hold/joint_hold.ino").read_text()
        self.assertIn("PHYSICAL_SETUP_VERIFIED = false", sketch)
        self.assertNotIn("Braccio.begin", sketch)
        profile = (ROOT / "commissioning/joint_hold/sketch.yaml").read_text()
        self.assertIn("arduino:zephyr (1.1.0)", profile)
        self.assertIn("Servo (1.3.0)", profile)  # preserve this historical software-PWM comparison
        self.assertNotIn("Arduino_HardwareServo", profile)
        self.assertIn("ARM_CALIBRATED = false", (ROOT / "sketch/sketch.ino").read_text())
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

    def test_host_polls_to_completion_with_heartbeats(self):
        calls, states = [], iter((4, 5, 6, 7, 8, 9))
        def call(name, **kwargs):
            calls.append(name)
            return next(states) if name == "commission_state" else True
        answers = iter(("PREPARE", "OPEN", "EXERCISE"))
        with patch.object(commission_joint_hold, "preflight") as preflight, \
                patch.object(commission_joint_hold.time, "sleep"):
            commission_joint_hold.run_test(SimpleNamespace(call=call), camera="/dev/video0", confirm=lambda _: next(answers))
            preflight.assert_called_once_with(unittest.mock.ANY, "/dev/video0")
        self.assertEqual(calls.count("commission_exercise"), 1)
        self.assertEqual(calls.count("commission_alive"), 5)
        self.assertEqual(calls[-1], "commission_stop")

    def test_host_stops_on_uncertain_command_stopped_state_and_deadline(self):
        for mode in ("uncertain", "stopped", "deadline", "cancel"):
            calls = []
            def call(name, **kwargs):
                calls.append(name)
                if name == "commission_exercise" and mode == "uncertain":
                    raise TimeoutError("Unknown outcome")
                return 10 if name == "commission_state" else True
            answers = iter(("PREPARE", "OPEN", "cancel" if mode == "cancel" else "EXERCISE"))
            with self.subTest(mode=mode), patch.object(commission_joint_hold, "preflight"), \
                    patch.object(commission_joint_hold.time, "monotonic", side_effect=[0, 21] if mode == "deadline" else None, return_value=0):
                with self.assertRaises((RuntimeError, TimeoutError)):
                    commission_joint_hold.run_test(SimpleNamespace(call=call), confirm=lambda _: next(answers))
            self.assertLessEqual(calls.count("commission_exercise"), 1)
            self.assertEqual(calls[-1], "commission_stop")


if __name__ == "__main__":
    unittest.main()
