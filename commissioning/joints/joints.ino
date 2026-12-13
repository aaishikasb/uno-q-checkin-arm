#include <Arduino_RouterBridge.h>
#include <Arduino_Modulino.h>
#include <Servo.h>

// Supervised V4 test only: the supported arm loses holding torque between joints.
constexpr bool PHYSICAL_SETUP_VERIFIED = false;
constexpr unsigned long SESSION_MS = 120000, HOST_TIMEOUT_MS = 10000;
constexpr int PINS[] = {11, 10, 9, 6, 5}; // M1 through M5; M6 is never attached.
constexpr int MIN_ANGLE[] = {0, 15, 0, 0, 0};
constexpr int MAX_ANGLE[] = {180, 165, 180, 180, 180};
constexpr int REFERENCE = 90, EXERCISE = 95;
constexpr bool validAngles() {
  for (int i = 0; i < 5; ++i)
    if (REFERENCE < MIN_ANGLE[i] || EXERCISE > MAX_ANGLE[i]) return false;
  return true;
}
static_assert(validAngles(), "Commissioning angles must stay inside joint limits");

Servo joint;
ModulinoDistance distanceSensor;
ModulinoBuzzer buzzer;
ModulinoPixels pixels;
int presence = 0, state = 0, nextJoint = 1, selectedPin = -1;
// State: 0 idle, 1 prepared, 2 supply confirmed, 3 finished/stopped.
unsigned long preparedAt = 0, lastContact = 0;

void disableJoint() {
  digitalWrite(12, LOW);
  if (joint.attached()) joint.detach();
  if (selectedPin >= 0) {
    pinMode(selectedPin, OUTPUT);
    digitalWrite(selectedPin, LOW);
  }
}

bool stopJoints() {
  disableJoint();
  state = 3;
  return true;
}

bool sessionAlive() {
  if (state != 1 && state != 2) return false;
  unsigned long now = millis();
  if (now - preparedAt >= SESSION_MS || now - lastContact >= HOST_TIMEOUT_MS) {
    stopJoints();
    return false;
  }
  return true;
}

bool commissioningEnabled() { return PHYSICAL_SETUP_VERIFIED; }
int moduleMask() { return presence; }
int jointState() { return state; }
bool heartbeat() {
  if (!PHYSICAL_SETUP_VERIFIED || !sessionAlive()) return false;
  lastContact = millis();
  return true;
}

bool prepareJoints() {
  if (!PHYSICAL_SETUP_VERIFIED || presence != 7 || state != 0) return false;
  disableJoint(); // The operator has physically disconnected the servo supply.
  preparedAt = lastContact = millis();
  state = 1;
  return true;
}

bool openJoints() {
  if (!PHYSICAL_SETUP_VERIFIED || presence != 7 || !sessionAlive() || state != 1) return false;
  // This confirms external power is connected; it does not enable the rail.
  disableJoint();
  state = 2;
  lastContact = millis();
  return true;
}

bool exerciseJoint(int ordinal) {
  if (!PHYSICAL_SETUP_VERIFIED || presence != 7 || !sessionAlive() || state != 2 ||
      ordinal != nextJoint || ordinal < 1 || ordinal > 5) return false;
  ++nextJoint; // Consume before actuation: an uncertain RPC result cannot replay a joint.
  lastContact = millis();
  disableJoint();
  selectedPin = PINS[ordinal - 1];
  joint.attach(selectedPin);
  if (!joint.attached()) { stopJoints(); return false; }
  joint.write(REFERENCE); // First positioning can traverse the unknown starting angle.

  unsigned long start = millis();
  while (millis() - start < 6000) {
    if (!sessionAlive()) return false;
    bool initial = millis() - start < 2000;
    digitalWrite(12, HIGH);
    delayMicroseconds(initial ? 80 : 75);
    digitalWrite(12, LOW);
    delayMicroseconds(initial ? 450 : 430);
  }
  digitalWrite(12, HIGH);
  for (int angle = REFERENCE + 1; angle <= EXERCISE; ++angle) {
    if (!sessionAlive()) return false;
    joint.write(angle);
    delay(100);
  }
  for (int angle = EXERCISE - 1; angle >= REFERENCE; --angle) {
    if (!sessionAlive()) return false;
    joint.write(angle);
    delay(100);
  }
  disableJoint();
  if (!sessionAlive()) return false;
  lastContact = millis();
  if (nextJoint == 6) state = 3;
  return true;
}

void setup() {
  pinMode(12, OUTPUT);
  digitalWrite(12, LOW);
  for (int pin : PINS) { pinMode(pin, OUTPUT); digitalWrite(pin, LOW); }
  pinMode(3, OUTPUT); digitalWrite(3, LOW); // Keep M6 quiet while the shared rail is on.
  Modulino.begin(Wire1);
  presence = (distanceSensor.begin() ? 1 : 0) | (buzzer.begin() ? 2 : 0) | (pixels.begin() ? 4 : 0);
  Bridge.begin();
  Bridge.provide_safe("commission_enabled", commissioningEnabled);
  Bridge.provide_safe("commission_modules", moduleMask);
  Bridge.provide_safe("commission_state", jointState);
  Bridge.provide_safe("commission_alive", heartbeat);
  Bridge.provide_safe("commission_prepare", prepareJoints);
  Bridge.provide_safe("commission_open", openJoints);
  Bridge.provide_safe("commission_joint", exerciseJoint);
  Bridge.provide_safe("commission_stop", stopJoints);
}

void loop() {
  if (state == 1 || state == 2) sessionAlive();
  delay(10);
}
