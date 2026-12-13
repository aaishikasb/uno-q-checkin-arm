#include <Arduino_RouterBridge.h>
#include <Arduino_Modulino.h>
#include <Arduino_HardwareServo.h>
#include <HardwareServo_api.h>
#include <math.h>

#ifndef BRACCIO_BUTTON_STATION
#define BRACCIO_BUTTON_STATION 0
#endif

// Enable only after checking shield revision, power isolation, mount and startup path.
constexpr bool ARM_CALIBRATED = false;
// Base, shoulder, elbow, wrist vertical, wrist rotation, gripper. Tune with the webcam mounted.
constexpr int SCAN_POSE[] = {90, 90, 90, 90, 90, 20};
constexpr int SERVO_PINS[] = {11, 10, 9, 6, 5, 3};
constexpr bool JOINT_ENABLED[] = {false, true, true, true, true, true};
constexpr int DANCE_OFFSETS[][6] = {
  // Wide wave, rise, opposite wave, bow, then two wrist accents.
  {0, 0, 0, -48, -70, 0}, {0, 30, -40, 48, 0, 0},
  {0, 0, 0, -48, 70, 0}, {0, -30, 40, 48, 0, 0},
  {0, -15, 20, -20, -35, 0}, {0, -5, 5, 20, -50, 0}
};
constexpr int DANCE_FRAME_COUNT = sizeof(DANCE_OFFSETS) / sizeof(DANCE_OFFSETS[0]);
constexpr unsigned long DANCE_DWELL_MS = 0, DANCE_FRAME_MS = 1200, PARK_MS = 1200;
constexpr uint32_t BRACCIO_PERIOD_US = 20000;
constexpr int BRACCIO_MIN_US = 544, BRACCIO_MAX_US = 2400;
constexpr int STEP_DELAY_MS = 20;
constexpr int APPROACH_MM = 300, RELEASE_MM = 450;
constexpr unsigned long SETTLE_MS = 800, CLEAR_MS = 1000, RESULT_MS = 2500;
constexpr int MIN_ANGLE[] = {0, 15, 0, 0, 0, 10};
constexpr int MAX_ANGLE[] = {180, 165, 180, 180, 180, 73};
constexpr bool validPoses() {
  for (int i = 0; i < 6; ++i) {
    if (SCAN_POSE[i] < MIN_ANGLE[i] || SCAN_POSE[i] > MAX_ANGLE[i]) return false;
    for (int frame = 0; frame < DANCE_FRAME_COUNT; ++frame) {
      int angle = SCAN_POSE[i] + DANCE_OFFSETS[frame][i];
      if (angle < MIN_ANGLE[i] || angle > MAX_ANGLE[i]) return false;
      if ((!JOINT_ENABLED[i] || i == 5) && DANCE_OFFSETS[frame][i] != 0) return false;
    }
  }
  return true;
}
static_assert(validPoses(), "Startup, scan and dance poses must stay within joint limits");
static_assert(RELEASE_MM > APPROACH_MM && APPROACH_MM > 0);

HardwareServo joints[6];
uint8_t pwmIndices[6] = {INVALID_SERVO, INVALID_SERVO, INVALID_SERVO,
                         INVALID_SERVO, INVALID_SERVO, INVALID_SERVO};
int pwmError = 0;
ModulinoBuzzer buzzer;
ModulinoPixels pixels;
ModulinoDistance distanceSensor;
#if BRACCIO_BUTTON_STATION
ModulinoButtons buttons;
uint8_t buttonStable = 0, buttonCandidate = 0;
bool buttonsReleased = false;
unsigned long buttonChanged = 0;
int lastConfirmedSignal = -1, replaySignal = -1;
unsigned long replayStarted = 0;
#endif
int controlMode() { return BRACCIO_BUTTON_STATION; }
bool buzzerPresent = false, pixelsPresent = false, distancePresent = false, armReady = false;
bool active = false, clear = false, motionEnabled = false;
// Shared with Python: -1 stopped/fault, 0 dancing, 1 parking, 2 scan-ready, 3 checking, 4 result.
int phase = -1, currentSignal = -1, danceFrame = 0;
bool danceDwelling = false;
unsigned long danceDwellStarted = 0;
float position[6], transitionFrom[6];
int transitionPhase = -1, transitionFrame = -1;
unsigned long transitionElapsed = 0;
bool transitionContinues = false;
unsigned long timingCount = 0, timingMin = 0, timingMax = 0, timingTotal = 0, timingOver30 = 0;
unsigned long timingPrevious = 0;
bool timingStarted = false;
unsigned long lastContact = 0, lastSignal = 0, lastStep = 0, lastMotion = 0;
unsigned long lastDistancePoll = 0, lastValidDistance = 0, clearSince = 0, lastPixels = 0;
unsigned long lastBeep = 0;
int beepsRemaining = 0;
float distanceMM = NAN;
enum Fault { NO_FAULT = 0, HEARTBEAT_TIMEOUT = 1, DISTANCE_I2C_FAILURE = 2,
             DISTANCE_INVALID = 3, SERVO_PWM_FAILURE = 4 };
Fault lastFault = NO_FAULT;
int lastDistanceI2CStatus = -1;

void color(uint8_t r, uint8_t g, uint8_t b) {
  if (!pixelsPresent) return;
  for (int i = 0; i < 8; ++i) pixels.set(i, r, g, b, 15);
  pixels.show();
}

void setSignal(int state) {
#if BRACCIO_BUTTON_STATION
  replaySignal = -1;
#endif
  currentSignal = state;
  lastSignal = millis();
  beepsRemaining = state == 4 ? 3 : state == 3 ? 2 : state == 2 ? 1 : 0;
  lastBeep = lastSignal - 300;
  if (buzzerPresent) buzzer.noTone();
}

bool feedbackReady() { return buzzerPresent && pixelsPresent && distancePresent; }
bool heartbeat() { lastContact = millis(); return true; }
int scanState() { return !BRACCIO_BUTTON_STATION && phase == 2 && !isfinite(distanceMM) ? 1 : phase; }
// Cached startup presence bits: selected input (Distance or Buttons)=1, Buzzer=2, Pixels=4.
int moduleMask() { return (distancePresent ? 1 : 0) | (buzzerPresent ? 2 : 0) | (pixelsPresent ? 4 : 0); }
int distanceReading() {
  return lastDistanceI2CStatus == 0 && isfinite(distanceMM) && distanceMM >= 0 ? int(distanceMM) : -1;
}
int distanceI2CStatus() { return lastDistanceI2CStatus; } // -1 until the first poll; otherwise Wire's result
int faultReason() { return lastFault; } // retained through stop/cleanup until explicit restart
int pwmStatus() { return pwmError; } // PWM failures require intervention; restart cannot clear them.

bool writeJoint(int joint, float angle) {
  if (!JOINT_ENABLED[joint]) return false;
  uint32_t pulse = lroundf(BRACCIO_MIN_US + angle * (BRACCIO_MAX_US - BRACCIO_MIN_US) / 180.0f);
  int result = _hwservo_pwm_set_pulse_us(pwmIndices[joint], BRACCIO_PERIOD_US, pulse);
  if (result != 0 && pwmError == 0) pwmError = result;
  return result == 0;
}

void discardArmStartup() {
  digitalWrite(12, LOW);
  for (int i = 0; i < 6; ++i) {
    if (!JOINT_ENABLED[i]) continue;
    // HardwareServo 0.0.1 detach does not stop PWM; zero it with the rail off first.
    if (pwmIndices[i] != INVALID_SERVO) {
      int result = _hwservo_pwm_set_pulse_us(pwmIndices[i], BRACCIO_PERIOD_US, 0);
      if (result != 0 && pwmError == 0) pwmError = result;
    }
    if (joints[i].attached()) joints[i].detach();
    pwmIndices[i] = INVALID_SERVO;
    pinMode(SERVO_PINS[i], OUTPUT);
    digitalWrite(SERVO_PINS[i], LOW);
  }
  armReady = false;
}

int readDistanceRegister(uint16_t address, uint8_t count) {
  const uint8_t pointer[] = {uint8_t(address >> 8), uint8_t(address)};
  Wire1.beginTransmission(0x29);
  if (Wire1.write(pointer, sizeof(pointer)) != sizeof(pointer) || Wire1.endTransmission(false) != 0)
    return -1;
  if (Wire1.requestFrom(uint8_t(0x29), count) != count) return -1;
  int value = 0;
  for (uint8_t i = 0; i < count; ++i) {
    int next = Wire1.read();
    if (next < 0) return -1;
    value = (value << 8) | next;
  }
  return value;
}
// ST's CD/ED result registers are read without clearing interrupts or changing ranging configuration.
int distanceModel() { return readDistanceRegister(0x010F, 2); } // CD=0xEBAA, ED=0xECAA; -1 read failure
int distanceRawStatus() { return readDistanceRegister(0x0089, 1); } // raw byte; low five bits use ST's mapping
int readDistanceKcps(uint16_t address) {
  int value = readDistanceRegister(address, 2);
  return value < 0 ? -1 : value * 8; // ST's signal, ambient and threshold registers use 8 kcps per count.
}
int distanceSignalKcps() { return readDistanceKcps(0x008E); }
int distanceAmbientKcps() { return readDistanceKcps(0x0090); }
int distanceThresholdKcps() { return readDistanceKcps(0x0066); }

bool stopScanner() {
  motionEnabled = false;
  transitionPhase = -1;
  if (!active && phase == -1 && currentSignal == 4) return true;
  active = false;
  phase = -1;                              // hold all joints, including the camera gripper
  setSignal(4);
  return true;
}

bool signalResult(int state) {
  if (!feedbackReady() || state < 0 || state > 4) return false;
  if (state == 0) {
    if (pwmError != 0) return false;
    lastFault = NO_FAULT;
    lastDistanceI2CStatus = -1;
    active = true;                          // explicit start/restart only
    phase = BRACCIO_BUTTON_STATION ? 0 : 1;
#if BRACCIO_BUTTON_STATION
    buttonsReleased = false; // A held button cannot authorize a new session.
    buttonStable = buttonCandidate = 0;
    buttonChanged = millis();
#endif
    transitionPhase = -1;
    lastMotion = lastValidDistance = millis();
    clear = false;
  } else {
    if (!active) return false;
    if (state == 1 && scanState() != 2) return false;
    if ((state == 2 || state == 3) && phase != 3) return false;
#if BRACCIO_BUTTON_STATION
    if (phase == 3 && state >= 2) lastConfirmedSignal = state;
#endif
    phase = state == 1 ? 3 : 4;
  }
  heartbeat();
  setSignal(state);
  return true;
}

bool initializeArm(bool (*startupAllowed)(), bool servoPowerAllowed) {
  if (!feedbackReady() || active || pwmError != 0) return false;
  if (startupAllowed && !startupAllowed()) return false;
  lastContact = millis();
  transitionPhase = -1;
  if (!servoPowerAllowed) digitalWrite(12, LOW);
  if (armReady) { motionEnabled = true; return true; }
  digitalWrite(12, LOW);
  // Attach every enabled channel before setting periods: attach uses analogWrite(0),
  // which can temporarily change the timer shared by another servo channel.
  for (int i = 0; i < 6; ++i) {
    if (!JOINT_ENABLED[i]) continue;
    pwmIndices[i] = joints[i].attach(SERVO_PINS[i], BRACCIO_MIN_US, BRACCIO_MAX_US);
    if (pwmIndices[i] == INVALID_SERVO || !joints[i].attached()) {
      pwmError = -1;
      break;
    }
  }
  if (pwmError == 0) {
    for (int i = 0; i < 6; ++i) {
      if (JOINT_ENABLED[i] && !writeJoint(i, SCAN_POSE[i])) break;
      position[i] = SCAN_POSE[i];
    }
  }
  if (pwmError != 0) {
    lastFault = SERVO_PWM_FAILURE;
    discardArmStartup();
    stopScanner();
    return false;
  }
  // V4 soft-start, bounded below the ten-second host watchdog. Startup commands
  // SCAN_POSE directly; its physical path must be included in mount calibration.
  unsigned long started = millis();
  while (millis() - started < 6000) {
    if (startupAllowed && !startupAllowed()) {
      discardArmStartup();
      stopScanner();
      return false;
    }
    bool initial = millis() - started < 2000;
    digitalWrite(12, servoPowerAllowed ? HIGH : LOW);
    delayMicroseconds(initial ? 80 : 75);
    digitalWrite(12, LOW);
    delayMicroseconds(initial ? 450 : 430);
  }
  digitalWrite(12, servoPowerAllowed ? HIGH : LOW);
  motionEnabled = true;
  armReady = true;
  return true;
}

bool startArm() {
  if (!ARM_CALIBRATED) return false;
  return initializeArm(nullptr, true);
}

void updateDistance(unsigned long now) {
  if (now - lastDistancePoll < 50) return;
  lastDistancePoll = now;
  // Modulino can retain a cached range; check presence before trusting it.
  Wire1.beginTransmission(0x29);
  lastDistanceI2CStatus = Wire1.endTransmission();
  if (lastDistanceI2CStatus != 0) {
    lastFault = DISTANCE_I2C_FAILURE;
    stopScanner();
    return;
  }
  distanceMM = distanceSensor.available() ? distanceSensor.get() : NAN;
  if (isfinite(distanceMM) && distanceMM >= 0) {
    lastValidDistance = now;
    if (distanceMM <= APPROACH_MM && phase == 0) {
      phase = 1;
      danceDwelling = false;
      lastMotion = now;
    }
  }
  // Invalid/out-of-range readings never authorize movement or re-arm the scanner.
  if (!isfinite(distanceMM) || distanceMM < RELEASE_MM) clear = false;
  else if (!clear) { clear = true; clearSince = now; }
  if (now - lastValidDistance > 1000) {
    lastFault = DISTANCE_INVALID;
    stopScanner();
  }
}

// One tangent per periodic waypoint: reverse smoothly at extrema, carry speed through crossings.
float danceTangent(int frame, int joint) {
  float before = DANCE_OFFSETS[frame][joint] - DANCE_OFFSETS[(frame + DANCE_FRAME_COUNT - 1) % DANCE_FRAME_COUNT][joint];
  float after = DANCE_OFFSETS[(frame + 1) % DANCE_FRAME_COUNT][joint] - DANCE_OFFSETS[frame][joint];
  if (before * after <= 0) return 0;
  float limit = 3.0f * fminf(fabsf(before), fabsf(after));
  return copysignf(fminf(fabsf((before + after) * 0.5f), limit), before);
}

float interpolatePose(float from, float target, float startTangent, float endTangent, float t) {
  float t2 = t * t;
  return from + (target - from) * t2 * (3.0f - 2.0f * t) +
         startTangent * t * (1.0f - t) * (1.0f - t) + endTangent * t2 * (t - 1.0f);
}

void resetMotionTiming() {
  timingCount = timingMin = timingMax = timingTotal = timingOver30 = timingPrevious = 0;
  timingStarted = false;
}

// Intervals between serviced updates, independent of lastStep resets during retargeting.
void recordMotionTiming(unsigned long now) {
  if (timingStarted) {
    unsigned long interval = now - timingPrevious;
    if (timingCount == 0 || interval < timingMin) timingMin = interval;
    if (interval > timingMax) timingMax = interval;
    ++timingCount;
    timingTotal += interval;
    if (interval > 30) ++timingOver30;
  }
  timingPrevious = now;
  timingStarted = true;
}

int motionTimingMetric(int metric) {
  switch (metric) {
    case 0: return timingCount;
    case 1: return timingMin;
    case 2: return timingMax;
    case 3: return timingTotal;
    case 4: return timingOver30;
    default: return -1;
  }
}

bool stepArm(unsigned long now) {
  if (phase != 0 && phase != 1) return false;
  if (!motionEnabled) return true; // The sensor/feedback-only flow has no servo trajectory.
  bool advancedFrame = false;
  if (phase == 0 && danceDwelling) {
    if (now - danceDwellStarted < DANCE_DWELL_MS) return false;
    danceFrame = (danceFrame + 1) % DANCE_FRAME_COUNT;
    danceDwelling = false;
    advancedFrame = true;
  }
  int frame = phase == 0 ? danceFrame : -1;
  if (transitionPhase != phase || transitionFrame != frame) {
    transitionContinues = phase == 0 && transitionPhase == 0 && advancedFrame;
    transitionPhase = phase;
    transitionFrame = frame;
    transitionElapsed = 0;
    for (int i = 0; i < 6; ++i) transitionFrom[i] = position[i];
    // Consecutive dance frames share their velocity and update cadence. Entry/park retarget without a jump.
    if (!transitionContinues) lastStep = now;
  }
  if (now - lastStep < STEP_DELAY_MS) return false;
  lastStep = now;
  recordMotionTiming(now);
  unsigned long duration = phase == 0 ? DANCE_FRAME_MS : PARK_MS;
  // Count only serviced updates: a delayed loop or invalid Distance cannot cause catch-up motion.
  transitionElapsed = transitionElapsed + STEP_DELAY_MS < duration ? transitionElapsed + STEP_DELAY_MS : duration;
  float t = float(transitionElapsed) / duration;
  bool reached = true;
  for (int i = 0; i < 6; ++i) {
    if (!JOINT_ENABLED[i]) continue;
    float target = SCAN_POSE[i] + (phase == 0 ? DANCE_OFFSETS[danceFrame][i] : 0);
    float startTangent = transitionContinues ? danceTangent((danceFrame + DANCE_FRAME_COUNT - 1) % DANCE_FRAME_COUNT, i) : 0;
    float endTangent = phase == 0 ? danceTangent(danceFrame, i) : 0;
    float next = transitionElapsed == duration ? target :
                 interpolatePose(transitionFrom[i], target, startTangent, endTangent, t);
    if (position[i] != next) {
      if (!writeJoint(i, next)) {
        lastFault = SERVO_PWM_FAILURE;
        stopScanner();
        return false;
      }
      position[i] = next;
      lastMotion = now;
    }
    if (position[i] != target) reached = false;
  }
  if (phase == 0 && reached) { danceDwelling = true; danceDwellStarted = now; }
  return reached;
}

void updateArm(unsigned long now) {
  if (!BRACCIO_BUTTON_STATION && (!isfinite(distanceMM) || distanceMM < 0)) { lastStep = now; return; }
  bool reached = stepArm(now);
  if (phase == 1 && reached && now - lastMotion >= SETTLE_MS) {
    if (BRACCIO_BUTTON_STATION || distanceMM <= APPROACH_MM) phase = 2;
    else if (clear && now - clearSince >= CLEAR_MS) {
      phase = 0;
      danceFrame = 0;
      danceDwelling = false;
    }
  }
}

void updateFeedback(unsigned long now) {
  int feedbackSignal = currentSignal;
  unsigned long feedbackStarted = lastSignal;
#if BRACCIO_BUTTON_STATION
  if (replaySignal >= 0 && now - replayStarted >= RESULT_MS) {
    replaySignal = -1;
    beepsRemaining = 0;
    if (buzzerPresent) buzzer.noTone();
  }
  if (replaySignal >= 0) { feedbackSignal = replaySignal; feedbackStarted = replayStarted; }
#endif
  if (feedbackSignal < 0) return;
  if (buzzerPresent && beepsRemaining && now - lastBeep >= 300) {
    buzzer.tone(feedbackSignal == 4 ? 220 : 1047, 150);
    --beepsRemaining;
    lastBeep = now;
  }
  if (now - lastPixels < 100) return;
  lastPixels = now;
  if (feedbackSignal == 4) color((now - feedbackStarted) / 300 % 2 == 0 ? 255 : 0, 0, 0);
  else if (feedbackSignal == 2) color(0, 255, 0);
  else if (feedbackSignal == 3) color(255, 100, 0);
  else if (phase == 0 && pixelsPresent) {
    const uint8_t rainbow[][3] = {{255, 0, 0}, {255, 100, 0}, {255, 255, 0},
      {0, 255, 180}, {0, 80, 255}, {100, 0, 255}, {255, 0, 150}};
    for (int i = 0; i < 8; ++i) {
      int offset = (i + now / 150) % (sizeof(rainbow) / sizeof(rainbow[0]));
      pixels.set(i, rainbow[offset][0], rainbow[offset][1], rainbow[offset][2], offset % 3 ? 15 : 0);
    }
    pixels.show();
  } else if (phase == 3) color(0, 70, 255);
  else color(25, 25, 25);
}

#if BRACCIO_BUTTON_STATION
void updateButtons(unsigned long now) {
  // Read the complete packet directly: Modulino 0.10.0 update() uses an unchecked buffer after read failure.
  uint8_t packet[4];
  if (Wire1.requestFrom(buttons.getAddress(), uint8_t(4)) != 4) {
    lastFault = DISTANCE_I2C_FAILURE; // Fault 2 means selected input disconnected.
    stopScanner();
    return;
  }
  for (int i = 0; i < 4; ++i) packet[i] = Wire1.read();
  if (packet[1] > 1 || packet[2] > 1 || packet[3] > 1) {
    lastFault = DISTANCE_I2C_FAILURE;
    stopScanner();
    return;
  }
  uint8_t pressed = packet[1] | (packet[2] << 1) | (packet[3] << 2);
  if (pressed != buttonCandidate) { buttonCandidate = pressed; buttonChanged = now; }
  if (now - buttonChanged < 50) return;
  uint8_t rising = pressed & ~buttonStable;
  buttonStable = pressed;
  if (!active) return;
  if (!buttonsReleased) { if (pressed == 0) buttonsReleased = true; return; }
  if (pressed == 1 && rising == 1 && phase == 0) {
    setSignal(0); // A new scan cancels any replay of the previous attendee's result.
    phase = 1;
    danceDwelling = false;
    lastMotion = now;
  } else if (pressed == 4 && rising == 4 && phase == 4 && now - lastSignal >= RESULT_MS) {
    phase = 0; // Staff explicitly confirms the path is clear.
    danceFrame = 0;
    danceDwelling = false;
    setSignal(0);
  } else if (pressed == 2 && rising == 2 && (phase == 0 || phase == 4) && lastConfirmedSignal >= 0) {
    replaySignal = lastConfirmedSignal; // Feedback only: preserve motion, phase and the result dwell clock.
    replayStarted = now;
    beepsRemaining = replaySignal == 4 ? 3 : replaySignal == 3 ? 2 : 1;
    lastBeep = now - 300;
    buzzer.noTone();
  }
}
#endif

void setup() {
  pinMode(12, OUTPUT);
  digitalWrite(12, LOW);                     // servo supply gated until explicit initialization
  for (int pin : SERVO_PINS) { pinMode(pin, OUTPUT); digitalWrite(pin, LOW); }
  Modulino.begin(Wire1);
  buzzerPresent = buzzer.begin();
  pixelsPresent = pixels.begin();
#if BRACCIO_BUTTON_STATION
  distancePresent = buttons.begin();
#else
  distancePresent = distanceSensor.begin();
#endif
  color(255, 100, 0);
  Bridge.begin();
  // Run callbacks between loop iterations so I2C, servo and state updates cannot race.
  Bridge.provide_safe("checkin_control_mode", controlMode);
  Bridge.provide_safe("checkin_feedback_ready", feedbackReady);
  Bridge.provide_safe("checkin_signal", signalResult);
  Bridge.provide_safe("checkin_alive", heartbeat);
  Bridge.provide_safe("checkin_arm_start", startArm);
  Bridge.provide_safe("checkin_scan_state", scanState);
  Bridge.provide_safe("checkin_stop", stopScanner);
  Bridge.provide_safe("checkin_module_mask", moduleMask);
  Bridge.provide_safe("checkin_distance_mm", distanceReading);
  Bridge.provide_safe("checkin_distance_i2c", distanceI2CStatus);
  Bridge.provide_safe("checkin_fault", faultReason);
  Bridge.provide_safe("checkin_pwm_error", pwmStatus);
  Bridge.provide_safe("checkin_distance_model", distanceModel);
  Bridge.provide_safe("checkin_distance_raw_status", distanceRawStatus);
  Bridge.provide_safe("checkin_distance_signal_kcps", distanceSignalKcps);
  Bridge.provide_safe("checkin_distance_ambient_kcps", distanceAmbientKcps);
  Bridge.provide_safe("checkin_distance_threshold_kcps", distanceThresholdKcps);
}

void loop() {
  unsigned long now = millis();
  if ((active || motionEnabled) && now - lastContact > 10000) {
    lastFault = HEARTBEAT_TIMEOUT;
    stopScanner();
  }
#if BRACCIO_BUTTON_STATION
  if (active) updateButtons(now);
#else
  if (active) updateDistance(now);
#endif
  if (active) {
    updateArm(now);
    if (!BRACCIO_BUTTON_STATION && phase == 4 && now - lastSignal >= RESULT_MS && clear && now - clearSince >= CLEAR_MS) {
      phase = 1;
      lastMotion = now;
      setSignal(0);
    }
  }
  updateFeedback(now);
  delay(10);
}
