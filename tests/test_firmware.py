"""Run the actual sketch with fake hardware and a clock; no board or network required."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

STUBS = r"""
#include <cassert>
#include <cstdint>
#include <cmath>
#include <vector>
// Match the released library macros so project constants cannot collide.
#define SERVO_PERIOD_US 20000
#define SERVO_MIN_US 500
#define SERVO_MAX_US 2500
unsigned long clockMS = 100;
unsigned long fractionUS = 0;
unsigned long millis() { return clockMS; }
void delay(int ms) { clockMS += ms; }
void delayMicroseconds(int us) { fractionUS += us; clockMS += fractionUS / 1000; fractionUS %= 1000; }
constexpr int OUTPUT = 1, LOW = 0, HIGH = 1;
int rail = LOW;
bool forbidRailHigh = false;
bool attachedChannels[9] = {};
int pulses[9] = {};
void pinMode(int, int) {}
void digitalWrite(int pin, int value) {
  if (pin == 11) assert(value == LOW); // M1 is kept electrically disabled, never driven.
  if (pin == 12) {
    assert(!forbidRailHigh || value == LOW);
    if (value == HIGH) for (int index : {7, 6, 3, 2, 1}) assert(attachedChannels[index] && pulses[index] > 0);
    rail = value;
  }
}
struct WireFake {
  bool connected = true;
  bool shortRead = false;
  int reg = 0, offset = 0, model = 0xEBAA, rawStatus = 9;
  int signal = 125, ambient = 2, threshold = 128;
  int writes = 0, requests = 0;
  void beginTransmission(int address) { assert(address == 0x29); }
  int endTransmission(bool = true) { return connected ? 0 : 1; }
  size_t write(const uint8_t* bytes, size_t count) {
    assert(count == 2); // diagnostics write only the register pointer, never a register value
    reg = (bytes[0] << 8) | bytes[1];
    assert(reg == 0x010F || reg == 0x0089 || reg == 0x008E || reg == 0x0090 || reg == 0x0066);
    ++writes;
    return count;
  }
  int requestFrom(uint8_t address, uint8_t count) {
    assert(address == 0x29 && count == (reg == 0x0089 ? 1 : 2));
    offset = 0;
    ++requests;
    return shortRead ? 0 : count;
  }
  int read() {
    if (reg == 0x0089) return rawStatus;
    int value = reg == 0x010F ? model : reg == 0x008E ? signal : reg == 0x0090 ? ambient : threshold;
    return offset++ == 0 ? value >> 8 : value & 255;
  }
} Wire1;
struct ModulinoFake { void begin(WireFake&) {} } Modulino;
struct ModulinoBuzzer {
  std::vector<int> notes;
  bool begin() { return true; }
  void noTone() {}
  void tone(int frequency, int duration) { assert(duration == 150); notes.push_back(frequency); }
};
struct ModulinoPixels {
  int rgb[8][3] = {};
  bool begin() { return true; }
  void set(int i, int r, int g, int b, int brightness) {
    rgb[i][0] = brightness ? r : 0; rgb[i][1] = brightness ? g : 0; rgb[i][2] = brightness ? b : 0;
  }
  void show() {}
};
struct ModulinoDistance {
  float mm = 700;
  bool valid = true;
  bool begin() { return true; }
  bool available() { return valid; }
  float get() { return mm; }
};
constexpr uint8_t INVALID_SERVO = 255;
int failAttachPin = -1, failPulseIndex = -1;
std::vector<int> attachedPins;
struct PulseCall { int index, angle; unsigned long at; uint32_t pulse; };
std::vector<PulseCall> pulseCalls;
long map(long value, long inMin, long inMax, long outMin, long outMax) {
  return (value - inMin) * (outMax - outMin) / (inMax - inMin) + outMin;
}
struct HardwareServo {
  uint8_t index = INVALID_SERVO;
  uint8_t attach(int pin, int low, int high) {
    assert(pin != 11 && rail == LOW && index == INVALID_SERVO && low == 544 && high == 2400);
    attachedPins.push_back(pin);
    if (pin == failAttachPin) return INVALID_SERVO;
    switch (pin) {
      case 10: index = 7; break; case 9: index = 6; break;
      case 6: index = 3; break; case 5: index = 2; break;
      case 3: index = 1; break; default: assert(false);
    }
    attachedChannels[index] = true;
    return index;
  }
  bool attached() { return index != INVALID_SERVO; }
  void detach() {
    assert(rail == LOW && attached());
    attachedChannels[index] = false;
    index = INVALID_SERVO;
  }
};
int _hwservo_pwm_set_pulse_us(uint8_t index, uint32_t period, uint32_t pulse) {
  assert(index < 9 && index != 8 && attachedChannels[index] && period == 20000);
  int angle = pulse == 0 ? -1 : int(((pulse - 544) * 180 + 928) / 1856);
  pulseCalls.push_back({index, angle, millis(), pulse});
  if (index == failPulseIndex) { failPulseIndex = -1; return -5; }
  if (pulse == 0) { assert(rail == LOW); pulses[index] = 0; return 0; }
  assert(attachedPins.size() == 5); // Every channel attaches before any 50 Hz command.
  assert(angle >= 0 && angle <= 180);
  if (index == 1) assert(angle == 20); // M6 holds the camera; no dance movement.
  if (pulses[index]) {
    assert(std::abs(int(pulse) - pulses[index]) <= 27); // Six-pose routine: under 2.6 degrees per 20 ms, including pulse rounding.
  }
  pulses[index] = pulse;
  return 0;
}
struct BridgeFake {
  void begin() {}
  template<typename F> void provide_safe(const char*, F) {}
} Bridge;
"""

SCENARIO = r"""
void initializeSimulatedArm() {
  // Fake hardware only: exercise the actual checked output helper with the production gate still false.
  for (int i = 0; i < 6; ++i)
    if (JOINT_ENABLED[i]) pwmIndices[i] = joints[i].attach(SERVO_PINS[i], BRACCIO_MIN_US, BRACCIO_MAX_US);
  for (int i = 0; i < 6; ++i) {
    if (JOINT_ENABLED[i]) assert(writeJoint(i, SCAN_POSE[i]));
    position[i] = SCAN_POSE[i];
  }
  digitalWrite(12, HIGH);
  armReady = motionEnabled = true;
}
void advance(int ms, bool contact = true) {
  for (int i = 0; i < ms; i += 10) { if (contact) heartbeat(); loop(); }
}
void atRest() {
  for (int i = 0; i < 6; ++i) assert(position[i] == SCAN_POSE[i]);
}
void solid(int r, int g, int b) {
  for (auto& pixel : pixels.rgb) assert(pixel[0] == r && pixel[1] == g && pixel[2] == b);
}
void approach() {
  distanceSensor.mm = APPROACH_MM;
  advance(2200);
  assert(scanState() == 2);
  atRest();
}
int main() {
  setup();
  assert(feedbackReady());
  assert(moduleMask() == 7 && distanceReading() == -1 && distanceI2CStatus() == -1 && faultReason() == 0);
  assert(distanceModel() == 0xEBAA && distanceRawStatus() == 9);
  assert(distanceSignalKcps() == 1000 && distanceAmbientKcps() == 16 && distanceThresholdKcps() == 1024);
  Wire1.signal = 0; Wire1.ambient = Wire1.threshold = 65535;
  assert(distanceSignalKcps() == 0 && distanceAmbientKcps() == 524280 && distanceThresholdKcps() == 524280);
  Wire1.model = 0xECAA; Wire1.rawStatus = 4;
  assert(distanceModel() == 0xECAA && distanceRawStatus() == 4);
  Wire1.shortRead = true;
  assert(distanceModel() == -1 && distanceRawStatus() == -1);
  assert(distanceSignalKcps() == -1 && distanceAmbientKcps() == -1 && distanceThresholdKcps() == -1);
  Wire1.shortRead = false; Wire1.connected = false;
  int requests = Wire1.requests, writes = Wire1.writes;
  assert(distanceModel() == -1 && distanceRawStatus() == -1);
  assert(Wire1.requests == requests && Wire1.writes == writes + 2); // no retries on failure
  assert(distanceSignalKcps() == -1 && distanceAmbientKcps() == -1 && distanceThresholdKcps() == -1);
  Wire1.connected = true;
  assert(!active && !motionEnabled && phase == -1 && faultReason() == 0 && distanceI2CStatus() == -1);
  for (int mask = 0; mask < 8; ++mask) {
    distancePresent = mask & 1; buzzerPresent = mask & 2; pixelsPresent = mask & 4;
    assert(moduleMask() == mask);
  }
  distancePresent = buzzerPresent = pixelsPresent = true;
  assert(!startArm()); // production calibration guard remains enabled
  assert(attachedPins.empty() && pulseCalls.empty() && rail == LOW);
  initializeSimulatedArm();
  assert(signalResult(0));
  advance(1300);
  assert(phase == 0 && position[3] != SCAN_POSE[3]);
  assert(position[0] == SCAN_POSE[0] && position[5] == SCAN_POSE[5]);
  assert(distanceI2CStatus() == 0 && distanceReading() == 700 && faultReason() == 0);
  int rainbowStart = pixels.rgb[0][0];
  advance(150);
  assert(pixels.rgb[0][0] != rainbowStart || pixels.rgb[0][1] != pixels.rgb[1][1]);
  assert(buzzer.notes.empty());
  distanceSensor.mm = APPROACH_MM + 1;
  advance(200);
  assert(phase == 0);
  distanceSensor.mm = APPROACH_MM;
  float previousDistance[6];
  for (int i = 0; i < 6; ++i) previousDistance[i] = std::abs(position[i] - SCAN_POSE[i]);
  advance(60);
  assert(phase == 1 && scanState() != 2);
  for (int i = 0; i < 6; ++i) assert(std::abs(position[i] - SCAN_POSE[i]) <= previousDistance[i]);
  assert(!signalResult(1)); // no scan while the webcam moves/settles
  advance(2200);
  assert(scanState() == 2);
  atRest();

  assert(signalResult(1));
  distanceSensor.mm = 700;
  advance(6000);
  assert(phase == 3); // leaving during remote check-in never resumes the dance
  atRest();
  distanceSensor.mm = APPROACH_MM;
  assert(signalResult(2));
  advance(3000);
  assert(phase == 4 && buzzer.notes.size() == 1 && buzzer.notes[0] == 1047);
  solid(0, 255, 0);
  atRest();
  distanceSensor.mm = RELEASE_MM - 1;
  advance(3000);
  assert(phase == 4); // hysteresis prevents repeated check-ins at the threshold
  distanceSensor.mm = RELEASE_MM;
  advance(900);
  assert(phase == 4);
  advance(1800);
  assert(phase == 0 && currentSignal == 0);

  approach();
  assert(signalResult(1) && signalResult(3)); // duplicate is amber with two beeps, distinct from success
  advance(1000);
  assert(buzzer.notes.size() == 3 && buzzer.notes[1] == 1047 && buzzer.notes[2] == 1047);
  solid(255, 100, 0);
  distanceSensor.mm = 700;
  advance(3500);
  approach();
  assert(signalResult(4)); // unreadable/invalid QR can fail before remote check-in
  advance(1100);
  assert(buzzer.notes.size() == 6);
  for (int i = 3; i < 6; ++i) assert(buzzer.notes[i] == 220);
  int red = pixels.rgb[0][0];
  advance(300);
  assert(pixels.rgb[0][0] != red);
  solid(pixels.rgb[0][0], 0, 0);
  advance(3000);
  assert(phase == 4 && buzzer.notes.size() == 6);

  Wire1.connected = false;
  advance(1100);
  assert(!active && !motionEnabled && scanState() == -1 && buzzer.notes.size() == 9);
  assert(distanceI2CStatus() == 1 && distanceReading() == -1 && faultReason() == 2);
  stopScanner(); // Python cleanup must not add another three beeps
  assert(distanceModel() == -1 && faultReason() == 2 && distanceI2CStatus() == 1);
  advance(1000);
  assert(faultReason() == 2); // cleanup preserves the cause for diagnostics
  assert(buzzer.notes.size() == 9 && !signalResult(2));
  Wire1.connected = true;
  heartbeat();
  advance(1000);
  assert(scanState() == -1); // heartbeat alone cannot restart motion

  assert(signalResult(0));
  assert(faultReason() == 0 && distanceI2CStatus() == -1);
  advance(1000);
  assert(!motionEnabled && scanState() == 2); // --bridge after an arm run stays motionless
  distanceSensor.valid = false;
  advance(60);
  assert(scanState() == 1 && !signalResult(1));
  assert(distanceReading() == -1 && distanceI2CStatus() == 0 && faultReason() == 0);
  advance(1100);
  assert(scanState() == -1);
  assert(faultReason() == 3);
  stopScanner();
  assert(faultReason() == 3);
  distanceSensor.valid = true;
  assert(signalResult(0));
  assert(faultReason() == 0);
  advance(11000, false);
  assert(scanState() == -1 && !active); // scanner crash/watchdog
  assert(faultReason() == 1);
  stopScanner();
  assert(faultReason() == 1);
  motionEnabled = true; // interrupted arm start before signalResult(0)
  assert(stopScanner() && !motionEnabled && !active && phase == -1);
  assert(rail == HIGH && attachedPins.size() == 5 && pulses[1] > 0); // stop holds all enabled joints
}
"""

STARTUP = r"""
int main() {
  setup();
  assert(ARM_CALIBRATED && startArm());
  assert(armReady && motionEnabled && !active && rail == HIGH && millis() >= 6100);
  assert((attachedPins == std::vector<int>{10, 9, 6, 5, 3}));
  assert(pwmIndices[0] == INVALID_SERVO && pwmError == 0);
  for (int i = 0; i < 6; ++i) assert(position[i] == SCAN_POSE[i]);
  auto before = pulseCalls.size();
  delay(4100); loop(); // The watchdog also covers the gap before signalResult(0).
  assert(!motionEnabled && !active && phase == -1 && faultReason() == HEARTBEAT_TIMEOUT);
  assert(rail == HIGH && pulseCalls.size() == before);
  assert(startArm() && attachedPins.size() == 5); // normal restart preserves holding outputs
  assert(signalResult(0));
  unsigned long dwellAt = 0;
  int observedFrames = 0;
  for (int tick = 0; tick < 1000; ++tick) {
    heartbeat(); loop();
    if (phase == 0 && danceDwelling && !dwellAt) {
      dwellAt = danceDwellStarted;
      for (int i = 0; i < 6; ++i)
        if (JOINT_ENABLED[i]) assert(position[i] == SCAN_POSE[i] + DANCE_OFFSETS[danceFrame][i]);
      ++observedFrames;
    }
    if (dwellAt && !danceDwelling) { assert(millis() - dwellAt >= DANCE_DWELL_MS); dwellAt = 0; }
  }
  assert(observedFrames >= 4 && phase == 0);
  auto last = pulseCalls.size();
  failPulseIndex = pwmIndices[3];
  float lastWrist = position[3];
  int lastWristPulse = pulses[pwmIndices[3]];
  while (active) {
    lastWrist = position[3]; lastWristPulse = pulses[pwmIndices[3]];
    heartbeat(); loop();
  }
  assert(pwmError == -5 && faultReason() == SERVO_PWM_FAILURE && phase == -1 && !motionEnabled);
  assert(rail == HIGH && pulseCalls.size() > last);
  assert(pulseCalls.back().index == pwmIndices[3]); // failed step stops the rest of that update
  assert(position[3] == lastWrist && pulses[pwmIndices[3]] == lastWristPulse); // A failed command never advances position/output, even if its rounded pulse repeats.
  assert(!startArm() && !signalResult(0));
  auto failed = pulseCalls.size();
  stopScanner(); heartbeat(); loop();
  assert(pulseCalls.size() == failed && pwmError == -5 && faultReason() == SERVO_PWM_FAILURE);
}
"""


SMOOTH_TRANSITIONS = r"""
int main() {
  setup();
  assert(startArm());
  assert(STEP_DELAY_MS == 20 && DANCE_FRAME_MS == 1200 && PARK_MS == 1200 && DANCE_DWELL_MS == 0);
  phase = 0; danceFrame = 0; distanceMM = 700;
  assert(!stepArm(millis()));
  float previous = position[4], firstDelta = 0, middleDelta = 0, finalDelta = 0;
  bool fractional = false;
  for (int step = 1; step <= 60; ++step) {
    delay(20);
    bool reached = stepArm(millis());
    float delta = previous - position[4];
    assert(delta >= 0 && delta < 1.8f);
    assert(position[4] >= 20 && position[4] <= 90);
    assert(position[0] == 90 && position[5] == 20);
    fractional |= std::abs(position[4] - std::round(position[4])) > 0.001f;
    if (step == 1) firstDelta = delta;
    if (step == 30) { middleDelta = delta; assert(std::abs(position[4] - 55.0f) < 0.001f); }
    if (step == 60) { finalDelta = delta; assert(reached && danceDwelling && position[4] == 20); }
    else assert(!reached);
    previous = position[4];
  }
  assert(fractional && firstDelta < middleDelta / 10 && finalDelta < middleDelta / 10);
  delay(10); stepArm(millis()); // The completed pose hands off to the next frame without a dwell.
  assert(danceFrame == 1 && !danceDwelling);
  for (int i = 0; i < 35; ++i) { delay(20); updateArm(millis()); }
  float held[6];
  for (int i = 0; i < 6; ++i) held[i] = position[i];
  auto pulseCount = pulseCalls.size();
  auto elapsed = transitionElapsed;
  distanceMM = NAN;
  for (int i = 0; i < 40; ++i) { delay(20); updateArm(millis()); }
  assert(transitionElapsed == elapsed && pulseCalls.size() == pulseCount);
  for (int i = 0; i < 6; ++i) assert(position[i] == held[i]);
  distanceMM = 700; delay(20); updateArm(millis());
  assert(transitionElapsed == elapsed + 20); // No catch-up for the 800 ms sensor pause.
  for (int i = 0; i < 6; ++i) assert(std::abs(position[i] - held[i]) <= 2.6f);
  elapsed = transitionElapsed;
  delay(500); updateArm(millis());
  assert(transitionElapsed == elapsed + 20); // A delayed loop also advances just one bounded update.
  for (int i = 0; i < 6; ++i) held[i] = position[i];
  distanceSensor.mm = APPROACH_MM;
  updateDistance(millis());
  assert(phase == 1);
  pulseCount = pulseCalls.size();
  updateArm(millis());
  assert(pulseCalls.size() == pulseCount && transitionElapsed == 0);
  for (int i = 0; i < 6; ++i) assert(position[i] == held[i]); // Retargeting itself sends no jump.
  for (int step = 1; step <= 60; ++step) {
    delay(20); updateArm(millis());
    for (int i = 0; i < 6; ++i) {
      assert(position[i] >= std::min(held[i], float(SCAN_POSE[i])));
      assert(position[i] <= std::max(held[i], float(SCAN_POSE[i])));
    }
    if (step == 1) for (int i = 0; i < 6; ++i) assert(std::abs(position[i] - held[i]) < 0.1f);
  }
  for (int i = 0; i < 6; ++i) assert(position[i] == SCAN_POSE[i]);
  assert(phase == 1); // Exact endpoint still observes camera settling.
  for (int i = 0; i < 40; ++i) { delay(20); updateArm(millis()); }
  assert(phase == 2);
}
"""


DANCE_CONTINUITY = r"""
int main() {
  // Dense checks exercise the actual interpolator and periodic tangent calculation.
  for (int frame = 0; frame < DANCE_FRAME_COUNT; ++frame) {
    int previousFrame = (frame + DANCE_FRAME_COUNT - 1) % DANCE_FRAME_COUNT;
    int nextFrame = (frame + 1) % DANCE_FRAME_COUNT;
    float throughSpeed = 0;
    for (int joint = 0; joint < 6; ++joint) {
      float from = SCAN_POSE[joint] + DANCE_OFFSETS[previousFrame][joint];
      float target = SCAN_POSE[joint] + DANCE_OFFSETS[frame][joint];
      float following = SCAN_POSE[joint] + DANCE_OFFSETS[nextFrame][joint];
      float m0 = danceTangent(previousFrame, joint), m1 = danceTangent(frame, joint);
      throughSpeed += std::abs(m1);
      float low = SCAN_POSE[joint], high = SCAN_POSE[joint];
      for (int f = 0; f < DANCE_FRAME_COUNT; ++f) {
        low = std::min(low, float(SCAN_POSE[joint] + DANCE_OFFSETS[f][joint]));
        high = std::max(high, float(SCAN_POSE[joint] + DANCE_OFFSETS[f][joint]));
      }
      for (int tick = 0; tick <= 1000; ++tick) {
        float t = tick / 1000.0f;
        float value = interpolatePose(from, target, m0, m1, t);
        assert(value >= std::min(from, target) - 0.0001f && value <= std::max(from, target) + 0.0001f);
        if (frame == 0) {
          float entry = interpolatePose(SCAN_POSE[joint], target, 0, m1, t);
          assert(entry >= low - 0.0001f && entry <= high + 0.0001f);
        }
      }
      float incoming = (target - interpolatePose(from, target, m0, m1, 0.999f)) / 0.001f;
      float outgoing = (interpolatePose(target, following, m1, danceTangent(nextFrame, joint), 0.001f) - target) / 0.001f;
      assert(std::abs(incoming - m1) < 0.3f && std::abs(outgoing - m1) < 0.3f);
      assert(std::abs(incoming - outgoing) < 0.6f);
    }
    assert(throughSpeed > 10); // No intermediate waypoint stops every moving joint.
  }
  setup(); assert(startArm()); phase = 0; danceFrame = 0; distanceMM = 700;
  stepArm(millis());
  float before[6];
  int crossed = 0;
  for (int tick = 0; tick < 1800 && crossed < 8; ++tick) {
    for (int i = 0; i < 6; ++i) before[i] = position[i];
    delay(20); stepArm(millis());
    if (!danceDwelling) continue;
    float arrived[6], incoming[6];
    for (int i = 0; i < 6; ++i) { arrived[i] = position[i]; incoming[i] = position[i] - before[i]; }
    auto at = millis();
    delay(10); stepArm(millis());
    for (int i = 0; i < 6; ++i) assert(position[i] == arrived[i]);
    delay(10); stepArm(millis());
    assert(transitionContinues && transitionElapsed == STEP_DELAY_MS && millis() - at == 20);
    float movement = 0;
    for (int i = 1; i < 6; ++i) {
      float outgoing = position[i] - arrived[i];
      assert(std::abs(outgoing - incoming[i]) < 0.18f);
      movement += std::abs(outgoing);
    }
    assert(movement > 0.2f);
    ++crossed;
  }
  assert(crossed == 8);
}
"""


TIMING_COUNTERS = r"""
int main() {
  forbidRailHigh = true;
  setup();
  assert(initializeArm(nullptr, false) && rail == LOW && millis() >= 6100);
  resetMotionTiming();
  for (int i = 0; i < 5; ++i) assert(motionTimingMetric(i) == 0);
  assert(motionTimingMetric(-1) == -1 && motionTimingMetric(5) == -1);
  phase = 0; danceFrame = 0;
  stepArm(millis());
  delay(20); stepArm(millis());
  assert(motionTimingMetric(0) == 0); // First update establishes the timestamp, not an interval.
  delay(20); stepArm(millis());
  delay(55); stepArm(millis());
  assert(motionTimingMetric(0) == 2 && motionTimingMetric(1) == 20 && motionTimingMetric(2) == 55);
  assert(motionTimingMetric(3) == 75 && motionTimingMetric(4) == 1);
  delay(100); phase = 1; stepArm(millis());
  delay(20); stepArm(millis());
  assert(motionTimingMetric(0) == 3 && motionTimingMetric(2) == 120);
  assert(motionTimingMetric(3) == 195 && motionTimingMetric(4) == 2); // Retargeting cannot conceal a gap.
  int saved[5]; for (int i = 0; i < 5; ++i) saved[i] = motionTimingMetric(i);
  stopScanner(); discardArmStartup();
  for (int i = 0; i < 5; ++i) assert(motionTimingMetric(i) == saved[i]);
  assert(rail == LOW);
}
"""

STARTUP_FAILURE = r"""
int main() {
  setup();
  FAIL_SETUP;
  assert(!startArm());
  assert(pwmError == EXPECTED_ERROR && faultReason() == SERVO_PWM_FAILURE);
  assert(rail == LOW && !armReady && !motionEnabled && !active && phase == -1);
  for (int i = 0; i < 9; ++i) assert(!attachedChannels[i] && pulses[i] == 0);
  for (int i = 0; i < 6; ++i) assert(pwmIndices[i] == INVALID_SERVO);
  auto count = pulseCalls.size();
  assert(!startArm() && !signalResult(0));
  stopScanner(); heartbeat(); loop();
  assert(pulseCalls.size() == count && pwmError == EXPECTED_ERROR && faultReason() == SERVO_PWM_FAILURE);
}
"""


class FirmwareTests(unittest.TestCase):
    def test_dance_scan_results_and_faults(self):
        compiler = shutil.which("c++")
        if not compiler:
            self.skipTest("A C++ compiler is required for the firmware simulation")
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            for header in ("Arduino_RouterBridge.h", "Arduino_Modulino.h", "Arduino_HardwareServo.h", "HardwareServo_api.h"):
                (directory / header).touch()
            source = directory / "flow.cpp"
            binary = directory / "flow"
            sketch = (ROOT / "sketch/sketch.ino").read_text()
            self.assertIn("ARM_CALIBRATED = false", sketch)
            self.assertNotIn("Braccio.begin", sketch)
            scenarios = [(False, SCENARIO), (True, STARTUP), (True, SMOOTH_TRANSITIONS), (True, DANCE_CONTINUITY), (False, TIMING_COUNTERS)]
            for failure, expected in (("failAttachPin = 6", "-1"), ("failPulseIndex = 3", "-5")):
                scenarios.append((True, STARTUP_FAILURE.replace("FAIL_SETUP", failure).replace("EXPECTED_ERROR", expected)))
            for enabled, scenario in scenarios:
                actual = sketch.replace("ARM_CALIBRATED = false", "ARM_CALIBRATED = true") if enabled else sketch
                source.write_text(STUBS + actual + scenario)
                subprocess.run([compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                                "-fsanitize=undefined", "-fno-sanitize-recover=all",
                                "-I", str(directory), str(source), "-o", str(binary)], check=True)
                subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    unittest.main()
