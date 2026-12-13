"""Stationary diagnostics continue through invalid ranges without enabling outputs."""

from contextlib import redirect_stdout
import io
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
import sensor_test

STUBS = r"""
#include <cassert>
#include <cstdint>
#include <cmath>
#include <cstddef>
unsigned long clockMS = 0;
unsigned long millis() { return clockMS; }
void delay(int ms) { clockMS += ms; }
constexpr int OUTPUT = 1, LOW = 0;
int lowPins = 0;
void pinMode(int, int mode) { assert(mode == OUTPUT); }
void digitalWrite(int pin, int value) { assert(value == LOW); lowPins |= 1 << pin; }
struct WireFake {
  bool connected = true;
  int reg = 0, offset = 0, rawStatus = 9, signal = 256;
  void beginTransmission(int address) { assert(address == 0x29); }
  int endTransmission(bool = true) { return connected ? 0 : 1; }
  size_t write(const uint8_t* bytes, size_t count) {
    assert(count == 2);
    reg = (bytes[0] << 8) | bytes[1];
    assert(reg == 0x010F || reg == 0x0089 || reg == 0x008E || reg == 0x0090 || reg == 0x0066);
    return count;
  }
  int requestFrom(uint8_t address, uint8_t count) {
    assert(address == 0x29 && count == (reg == 0x0089 ? 1 : 2)); offset = 0; return count;
  }
  int read() {
    if (reg == 0x0089) return rawStatus;
    int value = reg == 0x010F ? 0xECAA : reg == 0x008E ? signal : reg == 0x0090 ? 24 : 128;
    return offset++ == 0 ? value >> 8 : value & 255;
  }
} Wire1;
struct ModulinoFake { void begin(WireFake&) {} } Modulino;
struct ModulinoBuzzer { bool begin() { return true; } };
struct ModulinoPixels { bool begin() { return true; } };
struct ModulinoDistance {
  bool valid = true;
  float mm = 200;
  int begins = 0, polls = 0;
  bool begin() { ++begins; return true; }
  bool available() { ++polls; return valid; }
  float get() { return mm; }
};
struct BridgeFake {
  void begin() {}
  template<typename F> void provide_safe(const char*, F) {}
} Bridge;
"""

SCENARIO = r"""
int main() {
  setup();
  for (int pin : {12, 11, 10, 9, 6, 5, 3}) assert(lowPins & (1 << pin));
  assert(moduleMask() == 7 && captureDistance() && distanceReading() == 200);
  assert(distanceModel() == 0xECAA && distanceSignalKcps() == 2048);
  assert(distanceAmbientKcps() == 192 && distanceThresholdKcps() == 1024);
  distanceSensor.valid = false; Wire1.rawStatus = 4; Wire1.signal = 95;
  for (int i = 0; i < 300; ++i) loop();
  assert(distanceSensor.polls > 30 && distanceSensor.begins == 1);
  assert(distanceReading() == 200); // Previous capture stays stable across polls.
  assert(captureDistance() && distanceReading() == -1 && distanceRawStatus() == 4);
  assert(distanceSignalKcps() == 760);
  distanceSensor.valid = true; distanceSensor.mm = 600; Wire1.rawStatus = 9;
  delay(50); loop(); captureDistance();
  assert(distanceReading() == 600 && distanceRawStatus() == 9);
  Wire1.connected = false; delay(50); loop(); captureDistance();
  assert(distanceI2CStatus() == 1 && distanceReading() == -1 && distanceSignalKcps() == -1);
  Wire1.connected = true; delay(50); loop(); captureDistance();
  assert(distanceReading() == 600 && distanceSensor.begins == 1);
}
"""


class SensorDiagnosticTests(unittest.TestCase):
    def test_firmware_freezes_samples_and_recovers_without_motion_or_restart(self):
        compiler = shutil.which("c++")
        if not compiler:
            self.skipTest("A C++ compiler is required")
        sketch = (ROOT / "commissioning/sensors/sensors.ino").read_text()
        self.assertNotIn("#include <Servo.h>", sketch)
        self.assertNotIn("#include <Braccio.h>", sketch)
        self.assertNotIn("HIGH", sketch)
        self.assertIn("constexpr bool ARM_CALIBRATED = false;", (ROOT / "sketch/sketch.ino").read_text())
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            for header in ("Arduino_RouterBridge.h", "Arduino_Modulino.h"):
                (directory / header).touch()
            source, binary = directory / "test.cpp", directory / "test"
            source.write_text("#include <initializer_list>\n" + STUBS + sketch + SCENARIO)
            subprocess.run([compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                            "-fsanitize=undefined", "-fno-sanitize-recover=all", "-I", str(directory),
                            str(source), "-o", str(binary)], check=True)
            subprocess.run([str(binary)], check=True)

    def test_host_captures_before_reading_and_never_starts_scanner(self):
        calls = []
        bridge = SimpleNamespace(call=lambda name, **_: calls.append(name) or
                                 (True if name == "checkin_distance_capture" else -1))
        result = sensor_test.capture(bridge)
        self.assertEqual(list(result), list(sensor_test.FIELDS))
        self.assertEqual(calls, ["checkin_distance_capture"] + [f"checkin_{name}" for name in sensor_test.FIELDS])
        bridge.call = lambda *_, **__: False
        with self.assertRaises(RuntimeError):
            sensor_test.capture(bridge)

    def test_host_logs_invalid_ranges_then_recovery_for_bounded_duration(self):
        for recovers in (False, True):
            clock = [0]
            sample = {field: -1 for field in sensor_test.FIELDS}
            sample.update(module_mask=7, distance_i2c=0)

            def snapshot(_):
                return {**sample, "distance_mm": 200 if recovers and clock[0] >= 15 else -1}

            with self.subTest(recovers=recovers), patch.object(sensor_test, "capture", side_effect=snapshot) as capture, \
                    patch.object(sensor_test.time, "monotonic", side_effect=lambda: clock[0]), \
                    patch.object(sensor_test.time, "sleep", side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(sensor_test.log_distance(object()), recovers)
            self.assertEqual(capture.call_count, 30)
            self.assertEqual(clock[0], 30)


if __name__ == "__main__":
    unittest.main()
