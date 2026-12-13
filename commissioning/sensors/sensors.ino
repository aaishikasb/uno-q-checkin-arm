#include <Arduino_RouterBridge.h>
#include <Arduino_Modulino.h>
#include <math.h>

// Stationary diagnostics only: no Servo objects, arm commands or power-enable path.
ModulinoDistance distanceSensor;
ModulinoBuzzer buzzer;
ModulinoPixels pixels;
int presence = 0;
unsigned long lastPoll = 0;
struct Sample {
  int mm = -1, i2c = -1, model = -1, rawStatus = -1;
  int signal = -1, ambient = -1, threshold = -1;
} latest, captured;

int readRegister(uint16_t address, uint8_t count) {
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

int readKcps(uint16_t address) {
  int value = readRegister(address, 2);
  return value < 0 ? -1 : value * 8;
}

void updateDistance() {
  Sample next;
  if (presence & 1) {
    Wire1.beginTransmission(0x29);
    next.i2c = Wire1.endTransmission();
    if (next.i2c == 0) {
      float mm = distanceSensor.available() ? distanceSensor.get() : NAN;
      if (isfinite(mm) && mm >= 0) next.mm = int(mm);
      next.model = readRegister(0x010F, 2);
      next.rawStatus = readRegister(0x0089, 1);
      next.signal = readKcps(0x008E);
      next.ambient = readKcps(0x0090);
      next.threshold = readKcps(0x0066);
    }
  }
  latest = next;
}

// Freeze one poll for the host's multiple RPC reads; register reads within a poll are sequential.
bool captureDistance() { captured = latest; return true; }
int moduleMask() { return presence; }
int distanceReading() { return captured.mm; }
int distanceI2CStatus() { return captured.i2c; }
int distanceModel() { return captured.model; }
int distanceRawStatus() { return captured.rawStatus; }
int distanceSignalKcps() { return captured.signal; }
int distanceAmbientKcps() { return captured.ambient; }
int distanceThresholdKcps() { return captured.threshold; }

void setup() {
  const int pins[] = {12, 11, 10, 9, 6, 5, 3};
  for (int pin : pins) { pinMode(pin, OUTPUT); digitalWrite(pin, LOW); }
  Modulino.begin(Wire1);
  presence = (distanceSensor.begin() ? 1 : 0) | (buzzer.begin() ? 2 : 0) | (pixels.begin() ? 4 : 0);
  updateDistance();
  Bridge.begin();
  Bridge.provide_safe("checkin_distance_capture", captureDistance);
  Bridge.provide_safe("checkin_module_mask", moduleMask);
  Bridge.provide_safe("checkin_distance_mm", distanceReading);
  Bridge.provide_safe("checkin_distance_i2c", distanceI2CStatus);
  Bridge.provide_safe("checkin_distance_model", distanceModel);
  Bridge.provide_safe("checkin_distance_raw_status", distanceRawStatus);
  Bridge.provide_safe("checkin_distance_signal_kcps", distanceSignalKcps);
  Bridge.provide_safe("checkin_distance_ambient_kcps", distanceAmbientKcps);
  Bridge.provide_safe("checkin_distance_threshold_kcps", distanceThresholdKcps);
}

void loop() {
  unsigned long now = millis();
  if (now - lastPoll >= 50) { lastPoll = now; updateDistance(); }
  delay(10);
}
