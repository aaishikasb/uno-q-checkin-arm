#include <Arduino_RouterBridge.h>
#include <Arduino_Modulino.h>
#include <Arduino_HardwareServo.h>
#include <HardwareServo_api.h>

// Supervised V4 test: support the arm because only the base receives a signal.
constexpr bool PHYSICAL_SETUP_VERIFIED = false;
constexpr unsigned long SESSION_MS = 300000, HOST_TIMEOUT_MS = 10000;
constexpr int BASE_PIN = 11, REFERENCE = 90, EXERCISE = 100;
constexpr int SERVO_PINS[] = {11, 10, 9, 6, 5, 3};
constexpr unsigned long REFERENCE_HOLD_MS = 3000, HOLD_MS = 1000, STEP_MS = 100;
static_assert(REFERENCE >= 0 && EXERCISE <= 180, "Base angles must stay within limits");

enum State { IDLE, PREPARED, POWER_CONFIRMED, SOFT_START, REFERENCE_HOLD,
             OUTWARD, OUTER_HOLD, RETURNING, FINAL_HOLD, COMPLETE, STOPPED };
HardwareServo baseJoint;
uint8_t pwmIndex = INVALID_SERVO;
int pwmError = 0;
ModulinoDistance distanceSensor;
ModulinoBuzzer buzzer;
ModulinoPixels pixels;
int presence = 0, state = IDLE, angle = REFERENCE;
unsigned long preparedAt = 0, lastContact = 0, stageAt = 0, stepAt = 0;

void disableJoint() {
  digitalWrite(12, LOW);
  // HardwareServo 0.0.1 detach does not stop PWM; explicitly zero it first.
  if (pwmIndex != INVALID_SERVO) {
    int result = _hwservo_pwm_set_pulse_us(pwmIndex, 20000, 0);
    if (result != 0 && pwmError == 0) pwmError = result;
  }
  if (baseJoint.attached()) baseJoint.detach();
  pwmIndex = INVALID_SERVO;
  pinMode(BASE_PIN, OUTPUT);
  digitalWrite(BASE_PIN, LOW);
}

bool writeBase(int value) {
  // The public write() drops driver errors; retain them before enabling power.
  int result = _hwservo_pwm_set_pulse_us(pwmIndex, 20000, map(value, 0, 180, 544, 2400));
  if (result != 0) pwmError = result;
  return result == 0;
}

int pwmStatus() { return pwmError; }

bool stopJoint() {
  disableJoint();
  if (state != COMPLETE) state = STOPPED;
  return true;
}

bool sessionAlive() {
  if (state < PREPARED || state > FINAL_HOLD) return false;
  unsigned long now = millis();
  if (now - preparedAt >= SESSION_MS || now - lastContact >= HOST_TIMEOUT_MS) {
    stopJoint();
    return false;
  }
  return true;
}

bool commissioningEnabled() { return PHYSICAL_SETUP_VERIFIED; }
int moduleMask() { return presence; }
int jointState() {
  if (state >= PREPARED && state <= FINAL_HOLD) sessionAlive();
  return state;
}
bool heartbeat() {
  if (!PHYSICAL_SETUP_VERIFIED || !sessionAlive()) return false;
  lastContact = millis();
  return true;
}

bool prepareJoint() {
  if (!PHYSICAL_SETUP_VERIFIED || presence != 7 || state != IDLE) return false;
  disableJoint(); // The operator has physically disconnected the servo supply.
  pwmIndex = baseJoint.attach(BASE_PIN, 544, 2400);
  if (pwmIndex == INVALID_SERVO || !baseJoint.attached()) { pwmError = -1; stopJoint(); return false; }
  if (!writeBase(REFERENCE)) { stopJoint(); return false; }
  angle = REFERENCE;
  preparedAt = lastContact = millis();
  state = PREPARED;
  return true;
}

bool openJoint() {
  if (!PHYSICAL_SETUP_VERIFIED || presence != 7 || !sessionAlive() || state != PREPARED) return false;
  // Confirmation of the external supply only; D12 remains low.
  state = POWER_CONFIRMED;
  lastContact = millis();
  return true;
}

bool exerciseJoint() {
  if (!PHYSICAL_SETUP_VERIFIED || presence != 7 || !sessionAlive() || state != POWER_CONFIRMED) return false;
  state = SOFT_START; // Consume before actuation: never replay an uncertain command.
  lastContact = millis();
  unsigned long start = millis();
  // Keep Braccio 2.0.4's tight V4 pulse timing; this phase stays below the watchdog.
  while (millis() - start < 6000) {
    if (!sessionAlive()) return false;
    bool initial = millis() - start < 2000;
    digitalWrite(12, HIGH);
    delayMicroseconds(initial ? 80 : 75);
    digitalWrite(12, LOW);
    delayMicroseconds(initial ? 450 : 430);
  }
  digitalWrite(12, HIGH);
  stageAt = millis();
  state = REFERENCE_HOLD;
  return true; // Remaining motion advances in loop(), allowing heartbeats and stop RPCs.
}

void setup() {
  pinMode(12, OUTPUT);
  digitalWrite(12, LOW);
  for (int pin : SERVO_PINS) { pinMode(pin, OUTPUT); digitalWrite(pin, LOW); }
  Modulino.begin(Wire1);
  presence = (distanceSensor.begin() ? 1 : 0) | (buzzer.begin() ? 2 : 0) | (pixels.begin() ? 4 : 0);
  Bridge.begin();
  Bridge.provide_safe("commission_enabled", commissioningEnabled);
  Bridge.provide_safe("commission_modules", moduleMask);
  Bridge.provide_safe("commission_state", jointState);
  Bridge.provide_safe("commission_pwm_error", pwmStatus);
  Bridge.provide_safe("commission_alive", heartbeat);
  Bridge.provide_safe("commission_prepare", prepareJoint);
  Bridge.provide_safe("commission_open", openJoint);
  Bridge.provide_safe("commission_exercise", exerciseJoint);
  Bridge.provide_safe("commission_stop", stopJoint);
}

void loop() {
  if (state >= PREPARED && state <= FINAL_HOLD && sessionAlive()) {
    unsigned long now = millis();
    if (state == REFERENCE_HOLD && now - stageAt >= REFERENCE_HOLD_MS) {
      state = OUTWARD;
      stepAt = now;
    } else if ((state == OUTWARD || state == RETURNING) && now - stepAt >= STEP_MS) {
      stepAt = now;
      angle += state == OUTWARD ? 1 : -1;
      if (!writeBase(angle)) { stopJoint(); return; }
      if (angle == EXERCISE || angle == REFERENCE) {
        state = angle == EXERCISE ? OUTER_HOLD : FINAL_HOLD;
        stageAt = now;
      }
    } else if (state == OUTER_HOLD && now - stageAt >= HOLD_MS) {
      state = RETURNING;
      stepAt = now;
    } else if (state == FINAL_HOLD && now - stageAt >= HOLD_MS) {
      disableJoint();
      state = pwmError == 0 ? COMPLETE : STOPPED;
    }
  }
  delay(1);
}
