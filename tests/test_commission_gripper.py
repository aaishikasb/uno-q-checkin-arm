"""Offline commissioning checks: no board, camera, account or network accessed."""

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
import commission_gripper


STUBS = r"""
#include <cassert>
#include <vector>
unsigned long clockUS = 0;
unsigned long millis() { return clockUS / 1000; }
void delay(int ms) { clockUS += ms * 1000; }
void delayMicroseconds(int us) { clockUS += us; }
constexpr int OUTPUT = 1, LOW = 0, HIGH = 1;
int rail = LOW, attachedPin = -1, attaches = 0;
std::vector<int> writes;
void pinMode(int pin, int mode) { assert(pin == 12 && mode == OUTPUT); }
void digitalWrite(int pin, int value) { assert(pin == 12); rail = value; }
int Wire1;
struct ModulinoFake { void begin(int&) {} } Modulino;
struct ModulinoDistance { bool begin() { return true; } };
struct ModulinoBuzzer { bool begin() { return true; } };
struct ModulinoPixels { bool begin() { return true; } };
struct Servo {
  bool isAttached = false;
  void attach(int pin) { assert(pin == 3 && rail == LOW); attachedPin = pin; ++attaches; isAttached = true; }
  bool attached() { return isAttached; }
  void detach() { assert(rail == LOW); isAttached = false; }
  void write(int value) { assert(isAttached && value >= 10 && value <= 15); writes.push_back(value); }
};
struct BridgeFake {
  void begin() {}
  template<typename F> void provide_safe(const char*, F) {}
} Bridge;
"""


class CommissioningTests(unittest.TestCase):
    def test_default_is_dormant_and_enabled_sequence_is_one_gripper_only(self):
        compiler = shutil.which("c++")
        if not compiler:
            self.skipTest("A C++ compiler is required")
        sketch = (ROOT / "commissioning/gripper/gripper.ino").read_text()
        self.assertIn("constexpr bool PHYSICAL_SETUP_VERIFIED = false;", sketch)
        self.assertIn("constexpr bool ARM_CALIBRATED = false;", (ROOT / "sketch/sketch.ino").read_text())
        profile = (ROOT / "commissioning/gripper/sketch.yaml").read_text()
        self.assertIn("arduino:zephyr (1.1.0)", profile)
        self.assertIn("Servo (1.3.0)", profile)  # preserve this historical software-PWM comparison
        self.assertNotIn("Arduino_HardwareServo", profile)
        scenarios = [r"""
int main() {
  setup();
  assert(!commissioningEnabled() && moduleMask() == 7 && state == 0);
  assert(!prepareGripper() && !openGripper() && !exerciseGripper());
  for (int i = 0; i < 100; ++i) loop();
  assert(attaches == 0 && writes.empty() && rail == LOW);
}
""", r"""
int main() {
  setup();
  assert(commissioningEnabled() && !openGripper() && !exerciseGripper());
  presence = 3; assert(!prepareGripper() && attaches == 0);
  presence = 7; assert(prepareGripper() && rail == LOW && state == 1);
  assert(!prepareGripper() && !exerciseGripper());
  assert(writes == std::vector<int>{10});
  assert(openGripper() && rail == HIGH && state == 2 && millis() >= 6000);
  assert(!openGripper());
  assert(exerciseGripper() && rail == LOW && state == 3 && !gripper.attached());
  assert(attaches == 1 && attachedPin == 3);
  assert((writes == std::vector<int>{10,11,12,13,14,15,14,13,12,11,10}));
  assert(!prepareGripper() && !openGripper() && !exerciseGripper());
  state = 0; // a separate simulated boot, to verify abandoned-session shutdown
  assert(prepareGripper());
  delay(SESSION_MS); loop();
  assert(state == 3 && rail == LOW && !gripper.attached() && !openGripper());
}
"""]
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            for header in ("Arduino_RouterBridge.h", "Arduino_Modulino.h", "Servo.h"):
                (directory / header).touch()
            for enabled, scenario in enumerate(scenarios):
                # Exercise the reviewed branch in memory only; the deliverable stays disabled.
                source = sketch.replace("PHYSICAL_SETUP_VERIFIED = false", "PHYSICAL_SETUP_VERIFIED = true") if enabled else sketch
                cpp, binary = directory / "test.cpp", directory / "test"
                cpp.write_text(STUBS + source + scenario)
                subprocess.run([compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                                "-fsanitize=undefined", "-fno-sanitize-recover=all", "-I", str(directory),
                                str(cpp), "-o", str(binary)], check=True)
                subprocess.run([str(binary)], check=True)

    def test_host_requires_camera_modules_and_compiled_activation_before_preparing(self):
        for camera_ok, modules, enabled in ((False, 7, True), (True, 3, True), (True, 7, False)):
            calls = []
            bridge = SimpleNamespace(call=lambda name, **kwargs: calls.append(name) or
                                     {"commission_modules": modules, "commission_enabled": enabled, "commission_stop": True}[name])
            with self.subTest(camera_ok=camera_ok, modules=modules, enabled=enabled), patch.object(
                    commission_gripper.subprocess, "run", return_value=SimpleNamespace(returncode=0 if camera_ok else 1)):
                with self.assertRaises(RuntimeError):
                    commission_gripper.run_test(bridge, confirm=lambda _: self.fail("No physical prompt before preflight passes"))
            self.assertFalse(any(name in calls for name in ("commission_prepare", "commission_open", "commission_exercise")))
            self.assertEqual(calls[-1], "commission_stop")

    def test_host_sends_one_cycle_and_stops_on_cancel(self):
        for answers, expected in ((["PREPARE", "OPEN", "EXERCISE"], ["commission_prepare", "commission_open", "commission_exercise", "commission_stop"]),
                                  (["PREPARE", "cancel"], ["commission_prepare", "commission_stop"])):
            calls, replies = [], iter(answers)
            bridge = SimpleNamespace(call=lambda name, **kwargs: calls.append(name) or True)
            with self.subTest(answers=answers), patch.object(commission_gripper, "preflight"):
                if "cancel" in answers:
                    with self.assertRaises(RuntimeError):
                        commission_gripper.run_test(bridge, confirm=lambda _: next(replies))
                else:
                    commission_gripper.run_test(bridge, confirm=lambda _: next(replies))
            self.assertEqual(calls, expected)


if __name__ == "__main__":
    unittest.main()
