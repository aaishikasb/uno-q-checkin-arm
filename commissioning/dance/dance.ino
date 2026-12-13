// Deployment copies sketch/sketch.ino beside this file as production_sketch.h.
#define setup productionSetup
#define loop productionLoop
#include "production_sketch.h"
#undef setup
#undef loop

constexpr bool PHYSICAL_SETUP_VERIFIED = false;
constexpr bool TIMING_ONLY = false; // A staged diagnostic keeps D12 LOW; its barrel must stay disconnected.
constexpr unsigned long REHEARSAL_SESSION_MS = 300000, REHEARSAL_WATCHDOG_MS = 10000;
constexpr unsigned long REHEARSAL_MOTION_MS = 35000, REHEARSAL_HOLD_MS = 1000;
constexpr int REHEARSAL_CYCLES = 3;
enum DanceState { IDLE, PREPARED, POWER_CONFIRMED, STARTING, DANCING, PARKING,
                  FINAL_HOLD, COMPLETE = 9, STOPPED = 10 };
int rehearsalState = IDLE;
int rehearsalCyclesCompleted = 0;
unsigned long preparedAt = 0, movementStarted = 0, holdStarted = 0;

bool commissioningEnabled() { return PHYSICAL_SETUP_VERIFIED; }
bool timingOnly() { return TIMING_ONLY; }

bool stopDance() {
  motionEnabled = active = false;
  phase = -1;
  discardArmStartup();
  currentSignal = -1;
  beepsRemaining = 0;
  if (buzzerPresent) buzzer.noTone();
  color(0, 0, 0);
  if (rehearsalState != COMPLETE || pwmError != 0) rehearsalState = STOPPED;
  return true;
}

bool rehearsalWithinLimits() {
  unsigned long now = millis();
  return rehearsalState >= PREPARED && rehearsalState <= FINAL_HOLD && pwmError == 0 &&
         now - preparedAt < REHEARSAL_SESSION_MS && now - lastContact < REHEARSAL_WATCHDOG_MS &&
         (rehearsalState < STARTING || now - movementStarted < REHEARSAL_MOTION_MS);
}

bool rehearsalAlive() {
  if (rehearsalWithinLimits()) return true;
  if (rehearsalState >= PREPARED && rehearsalState <= FINAL_HOLD) stopDance();
  return false;
}

bool danceHeartbeat() {
  if (!PHYSICAL_SETUP_VERIFIED || !rehearsalAlive()) return false;
  lastContact = millis();
  return true;
}

int danceState() { rehearsalAlive(); return rehearsalState; }

bool prepareDance() {
  if (!PHYSICAL_SETUP_VERIFIED || !feedbackReady() || rehearsalState != IDLE || pwmError != 0) return false;
  discardArmStartup(); // Servo supply is physically disconnected for PREPARE.
  if (pwmError != 0) { stopDance(); return false; }
  preparedAt = lastContact = millis();
  rehearsalState = PREPARED;
  return true;
}

bool openDance() {
  if (!PHYSICAL_SETUP_VERIFIED || !feedbackReady() || !rehearsalAlive() || rehearsalState != PREPARED) return false;
  rehearsalState = POWER_CONFIRMED;
  lastContact = millis();
  return true; // Acknowledges the host mode-specific supply check; D12 stays low until EXERCISE.
}

bool exerciseDance() {
  if (!PHYSICAL_SETUP_VERIFIED || !feedbackReady() || !rehearsalAlive() || rehearsalState != POWER_CONFIRMED) return false;
  rehearsalState = STARTING; // Consume before actuation; an uncertain call cannot be replayed.
  rehearsalCyclesCompleted = 0;
  movementStarted = lastContact = millis();
  if (!initializeArm(rehearsalWithinLimits, !TIMING_ONLY) || !rehearsalAlive()) { stopDance(); return false; }
  resetMotionTiming();
  phase = 0;
  danceFrame = 0;
  danceDwelling = false;
  lastStep = lastMotion = millis();
  setSignal(0);
  rehearsalState = DANCING;
  return true;
}

void setup() {
  productionSetup();
  Bridge.provide_safe("commission_enabled", commissioningEnabled);
  Bridge.provide_safe("commission_timing_only", timingOnly);
  Bridge.provide_safe("commission_timing", motionTimingMetric);
  Bridge.provide_safe("commission_modules", moduleMask);
  Bridge.provide_safe("commission_pwm_error", pwmStatus);
  Bridge.provide_safe("commission_state", danceState);
  Bridge.provide_safe("commission_alive", danceHeartbeat);
  Bridge.provide_safe("commission_prepare", prepareDance);
  Bridge.provide_safe("commission_open", openDance);
  Bridge.provide_safe("commission_exercise", exerciseDance);
  Bridge.provide_safe("commission_stop", stopDance);
}

void loop() {
  if (rehearsalState >= STARTING && rehearsalState <= FINAL_HOLD && rehearsalAlive()) {
    unsigned long now = millis();
    if (rehearsalState == DANCING && danceDwelling && danceFrame == DANCE_FRAME_COUNT - 1 &&
        now - danceDwellStarted >= DANCE_DWELL_MS) {
      ++rehearsalCyclesCompleted;
      if (rehearsalCyclesCompleted == REHEARSAL_CYCLES) {
        rehearsalState = PARKING;
        phase = 1;
        danceDwelling = false;
        lastMotion = now;
      }
    }
    if (rehearsalState == DANCING || rehearsalState == PARKING) {
      // Explicit supervised demonstration: use production stepping, without automatic Distance triggers.
      bool reached = stepArm(now);
      if (pwmError != 0 || phase == -1) { stopDance(); return; }
      if (rehearsalState == PARKING && reached && now - lastMotion >= SETTLE_MS) {
        rehearsalState = FINAL_HOLD;
        holdStarted = now;
      }
    } else if (now - holdStarted >= REHEARSAL_HOLD_MS) {
      rehearsalState = COMPLETE;
      stopDance(); // Quiet completion: rail low, zero PWM, detach; no attendance cue.
    }
  } else if (rehearsalState >= PREPARED && rehearsalState <= FINAL_HOLD) {
    rehearsalAlive();
  }
  updateFeedback(millis());
  delay(10);
}
