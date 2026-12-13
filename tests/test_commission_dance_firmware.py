"""Exercise the real one-shot wrapper and production stepper with fake hardware."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from test_firmware import STUBS

ROOT = Path(__file__).resolve().parents[1]

HELPERS = r"""
void stopped() {
  assert(rehearsalState == STOPPED && rail == LOW && !motionEnabled && !armReady && !active);
  for (int i = 0; i < 9; ++i) assert(!attachedChannels[i] && pulses[i] == 0);
  auto count = pulseCalls.size();
  assert(!prepareDance() && !openDance() && !exerciseDance() && !danceHeartbeat());
  stopDance(); loop();
  assert(pulseCalls.size() == count && rehearsalState == STOPPED);
}
void prepare() {
  forbidRailHigh = TIMING_ONLY;
  setup();
  assert(timingOnly() == TIMING_ONLY);
  assert(!ARM_CALIBRATED && !startArm());
  buzzerPresent = false; assert(!prepareDance()); buzzerPresent = true;
  assert(prepareDance() && rehearsalState == PREPARED && rail == LOW && attachedPins.empty());
  assert(!prepareDance() && !exerciseDance());
  assert(openDance() && rehearsalState == POWER_CONFIRMED && rail == LOW && attachedPins.empty());
  assert(!openDance());
}
void begin() {
  prepare();
  assert(exerciseDance() && rehearsalState == DANCING && rail == (TIMING_ONLY ? LOW : HIGH));
  assert(millis() - movementStarted >= 6000);
  assert(!exerciseDance());
  for (int i = 0; i < 5; ++i) assert(motionTimingMetric(i) == 0);
}
"""

DORMANT = r"""
int main() {
  setup();
  assert(!ARM_CALIBRATED && !PHYSICAL_SETUP_VERIFIED && !startArm());
  assert(!prepareDance() && !openDance() && !exerciseDance() && !danceHeartbeat());
  for (int i = 0; i < 100; ++i) loop();
  assert(rail == LOW && attachedPins.empty() && pulseCalls.empty());
}
"""

COMPLETE_RUN = r"""
int main() {
  begin();
  assert(!isfinite(distanceMM)); // Manual rehearsal does not fabricate a valid sensor reading.
  int visited[DANCE_FRAME_COUNT] = {}, previousFrame = -1, nextFrame = 0;
  for (unsigned long tick = 0; tick < REHEARSAL_MOTION_MS / 10 && rehearsalState != COMPLETE; ++tick) {
    if (millis() - lastContact >= 1000) assert(danceHeartbeat());
    loop();
    assert(rehearsalState != STOPPED);
    if (rehearsalState == DANCING && danceDwelling) {
      if (danceFrame != previousFrame) {
        assert(danceFrame == nextFrame);
        nextFrame = (nextFrame + 1) % DANCE_FRAME_COUNT;
        ++visited[danceFrame];
        previousFrame = danceFrame;
      }
      for (int i = 1; i < 6; ++i) assert(position[i] == SCAN_POSE[i] + DANCE_OFFSETS[danceFrame][i]);
    }
  }
  assert(REHEARSAL_CYCLES == 3 && rehearsalCyclesCompleted == 3);
  for (int reached : visited) assert(reached == 3);
  assert(REHEARSAL_MOTION_MS == 35000);
  assert(rehearsalState == COMPLETE && millis() - movementStarted < REHEARSAL_MOTION_MS);
  assert(millis() - movementStarted >= 27000); // Six-second startup plus all dance transitions and park/hold.
  assert(millis() - holdStarted >= REHEARSAL_HOLD_MS);
  for (int i = 0; i < 6; ++i) assert(position[i] == SCAN_POSE[i]);
  for (int i = 0; i < 9; ++i) assert(!attachedChannels[i] && pulses[i] == 0);
  assert(rail == LOW && !armReady && !motionEnabled && !active && currentSignal == -1);
  assert(buzzer.notes.empty()); // No fake attendance cue on normal completion.
  assert(motionTimingMetric(0) > 900 && motionTimingMetric(1) == 20);
  assert(motionTimingMetric(2) <= 30 && motionTimingMetric(4) == 0);
  assert(motionTimingMetric(3) >= motionTimingMetric(0) * 20);
  auto count = pulseCalls.size();
  assert(!prepareDance() && !openDance() && !exerciseDance());
  stopDance(); loop();
  assert(rehearsalState == COMPLETE && pulseCalls.size() == count);
}
"""

CASES = [
    COMPLETE_RUN,
    r"""int main() { begin(); delay(4100); loop(); stopped(); }""",
    r"""int main() { begin(); delay(REHEARSAL_MOTION_MS - (millis() - movementStarted));
                       lastContact = millis(); loop(); stopped(); }""",
    r"""int main() { prepare(); clockMS = preparedAt + REHEARSAL_SESSION_MS - 500;
                       lastContact = millis(); assert(!exerciseDance());
                       assert(millis() - preparedAt < REHEARSAL_SESSION_MS + 2); stopped(); }""",
    r"""int main() { prepare(); failAttachPin = 6; assert(!exerciseDance());
                       assert(pwmStatus() == -1); stopped(); }""",
    r"""int main() { begin(); failPulseIndex = pwmIndices[3];
                       for (int i = 0; i < 100 && rehearsalState != STOPPED; ++i) loop();
                       assert(pwmStatus() == -5 && faultReason() == SERVO_PWM_FAILURE); stopped(); }""",
    r"""int main() { begin(); stopDance(); stopped(); }""",
    r"""int main() { begin(); while (rehearsalState != FINAL_HOLD) { danceHeartbeat(); loop(); }
                       failPulseIndex = pwmIndices[3];
                       while (rehearsalState == FINAL_HOLD) { danceHeartbeat(); loop(); }
                       assert(pwmStatus() == -5 && rehearsalState == STOPPED && rail == LOW);
                       for (int i = 0; i < 9; ++i) assert(!attachedChannels[i]); }""",
]


class DanceFirmwareTests(unittest.TestCase):
    def test_three_cycles_same_motion_and_terminal_shutdown(self):
        compiler = shutil.which("c++")
        if not compiler:
            self.skipTest("A C++ compiler is required")
        sketch = (ROOT / "commissioning/dance/dance.ino").read_text()
        production = (ROOT / "sketch/sketch.ino").read_text()
        self.assertIn("ARM_CALIBRATED = false", production)
        self.assertIn("PHYSICAL_SETUP_VERIFIED = false", sketch)
        self.assertIn("TIMING_ONLY = false", sketch)
        self.assertIn('"commission_timing_only"', sketch)
        self.assertIn('"commission_timing"', sketch)
        self.assertNotIn("DANCE_OFFSETS[][6]", sketch)
        self.assertEqual((ROOT / "commissioning/dance/sketch.yaml").read_text(),
                         (ROOT / "sketch/sketch.yaml").read_text())
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            for header in ("Arduino_RouterBridge.h", "Arduino_Modulino.h", "Arduino_HardwareServo.h", "HardwareServo_api.h"):
                (directory / header).touch()
            (directory / "production_sketch.h").write_text(production)
            scenarios = [(False, False, DORMANT)] + [(True, timing, case) for timing in (False, True) for case in CASES]
            for enabled, timing, scenario in scenarios:
                actual = sketch.replace("PHYSICAL_SETUP_VERIFIED = false", "PHYSICAL_SETUP_VERIFIED = true") if enabled else sketch
                if timing:
                    actual = actual.replace("TIMING_ONLY = false", "TIMING_ONLY = true")
                source, binary = directory / "dance.cpp", directory / "dance"
                source.write_text(STUBS + actual + HELPERS + scenario)
                subprocess.run([compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                                "-fsanitize=undefined", "-fno-sanitize-recover=all", "-I", str(directory),
                                str(source), "-o", str(binary)], check=True)
                subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    unittest.main()
