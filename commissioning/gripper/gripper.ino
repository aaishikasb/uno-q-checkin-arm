#include <Arduino_RouterBridge.h>
#include <Arduino_Modulino.h>
#include <Servo.h>

// Review the V4 shield, isolated servo supply and supported empty arm first.
// This commissioning sketch is separate from production ARM_CALIBRATED.
constexpr bool PHYSICAL_SETUP_VERIFIED = false;
constexpr unsigned long SESSION_MS = 120000;
Servo gripper;
ModulinoDistance distanceSensor;
ModulinoBuzzer buzzer;
ModulinoPixels pixels;
int presence = 0, state = 0; // 0 idle, 1 prepared, 2 open, 3 finished/stopped
unsigned long preparedAt = 0;

bool commissioningEnabled() { return PHYSICAL_SETUP_VERIFIED; }
int moduleMask() { return presence; }
int gripperState() { return state; }

bool stopGripper() {
  digitalWrite(12, LOW); // V4 only: disable the shared servo rail before detaching.
  if (gripper.attached()) gripper.detach();
  state = 3;
  return true;
}

bool prepareGripper() {
  if (!PHYSICAL_SETUP_VERIFIED || presence != 7 || state != 0) return false;
  // The operator must physically disconnect servo power before this call.
  // Servo 1.3.0/Zephyr cannot accept write() before attach().
  digitalWrite(12, LOW);
  gripper.attach(3); // M6 only. The other five joints are never attached.
  if (!gripper.attached()) return false;
  gripper.write(10);
  preparedAt = millis();
  state = 1;
  return true;
}

bool openGripper() {
  if (!PHYSICAL_SETUP_VERIFIED || state != 1 || presence != 7) return false;
  // Adapter power must now be on. This first opening can traverse the full
  // unknown starting range; observe it before requesting the small exercise.
  // Same V4 soft-start timing as Braccio 2.0.4, without its six-joint startup.
  unsigned long start = millis();
  while (millis() - start < 6000) {
    bool initial = millis() - start < 2000;
    digitalWrite(12, HIGH);
    delayMicroseconds(initial ? 80 : 75);
    digitalWrite(12, LOW);
    delayMicroseconds(initial ? 450 : 430);
  }
  digitalWrite(12, HIGH);
  state = 2;
  return true;
}

bool exerciseGripper() {
  if (!PHYSICAL_SETUP_VERIFIED || state != 2 || presence != 7) return false;
  // Exactly one empty-gripper exercise, 1 degree per 100 ms. No sweep loop.
  for (int angle = 11; angle <= 15; ++angle) { gripper.write(angle); delay(100); }
  for (int angle = 14; angle >= 10; --angle) { gripper.write(angle); delay(100); }
  return stopGripper();
}

void setup() {
  pinMode(12, OUTPUT);
  digitalWrite(12, LOW);
  Modulino.begin(Wire1);
  presence = (distanceSensor.begin() ? 1 : 0) | (buzzer.begin() ? 2 : 0) | (pixels.begin() ? 4 : 0);
  Bridge.begin();
  Bridge.provide_safe("commission_enabled", commissioningEnabled);
  Bridge.provide_safe("commission_modules", moduleMask);
  Bridge.provide_safe("commission_state", gripperState);
  Bridge.provide_safe("commission_prepare", prepareGripper);
  Bridge.provide_safe("commission_open", openGripper);
  Bridge.provide_safe("commission_exercise", exerciseGripper);
  Bridge.provide_safe("commission_stop", stopGripper);
}

void loop() {
  // Bounded session even if the host disappears or waits at a prompt.
  if ((state == 1 || state == 2) && millis() - preparedAt >= SESSION_MS) stopGripper();
  delay(10);
}
