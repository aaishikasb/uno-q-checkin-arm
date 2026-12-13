#!/usr/bin/env python3
"""Export an offline preview by running the actual sketch with the test hardware stubs."""

import argparse
import hashlib
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]

TRACE = r"""
#include <iomanip>
#include <iostream>
template<typename T> void numbers(const T* values, int count) {
  std::cout << '[';
  for (int i = 0; i < count; ++i) {
    if (i) std::cout << ',';
    std::cout << static_cast<double>(values[i]);
  }
  std::cout << ']';
}
void sample(unsigned long start) {
  std::cout << '[' << millis() - start << ',' << phase << ',';
  numbers(position, 6);
  std::cout << "]\n";
}
int main() {
  std::cout << std::setprecision(9); // Preserve fractional float commands in JSON.
  std::cout << "{\"scan\":"; numbers(SCAN_POSE, 6);
  std::cout << ",\"enabled\":"; numbers(JOINT_ENABLED, 6);
  std::cout << ",\"minimum\":"; numbers(MIN_ANGLE, 6);
  std::cout << ",\"maximum\":"; numbers(MAX_ANGLE, 6);
  std::cout << ",\"offsets\":[";
  const int frameCount = sizeof(DANCE_OFFSETS) / sizeof(DANCE_OFFSETS[0]);
  for (int i = 0; i < frameCount; ++i) {
    if (i) std::cout << ',';
    numbers(DANCE_OFFSETS[i], 6);
  }
  std::cout << "],\"step_ms\":" << STEP_DELAY_MS
            << ",\"frame_ms\":" << DANCE_FRAME_MS
            << ",\"park_ms\":" << PARK_MS
            << ",\"dwell_ms\":" << DANCE_DWELL_MS
            << ",\"settle_ms\":" << SETTLE_MS
            << ",\"clear_ms\":" << CLEAR_MS
            << ",\"approach_mm\":" << APPROACH_MM
            << ",\"release_mm\":" << RELEASE_MM
            << ",\"calibrated\":" << int(ARM_CALIBRATED) << "}\n";
  setup();
  // Fake-hardware state injection only: the real calibration guard is unchanged.
  for (int i = 0; i < 6; ++i)
    if (JOINT_ENABLED[i]) pwmIndices[i] = joints[i].attach(SERVO_PINS[i], BRACCIO_MIN_US, BRACCIO_MAX_US);
  for (int i = 0; i < 6; ++i) {
    position[i] = SCAN_POSE[i];
    if (JOINT_ENABLED[i]) assert(writeJoint(i, SCAN_POSE[i]));
  }
  digitalWrite(12, HIGH);
  armReady = motionEnabled = true;
  assert(signalResult(0));
  const unsigned long start = millis();
  unsigned long readySince = 0;
  sample(start);
  while (millis() - start < 20000) {
    distanceSensor.mm = millis() - start >= 12000 ? APPROACH_MM : RELEASE_MM + 100;
    heartbeat();
    loop();
    sample(start); // Keep every loop so a keyframe with no dwell cannot be skipped.
    if (phase == 2 && !readySince) readySince = millis();
    if (readySince && millis() - readySince >= 1000) break;
  }
  assert(phase == 2);
  for (int i = 0; i < 6; ++i) assert(position[i] == SCAN_POSE[i]);
}
"""


def build_trace():
    compiler = shutil.which("c++")
    if not compiler:
        raise RuntimeError("A local C++ compiler is required for the offline sketch simulation.")
    sketch = ROOT / "sketch/sketch.ino"
    stubs = runpy.run_path(str(ROOT / "tests/test_firmware.py"))["STUBS"]
    with tempfile.TemporaryDirectory(prefix="braccio-motion-preview-") as directory:
        directory = Path(directory)
        for header in ("Arduino_RouterBridge.h", "Arduino_Modulino.h", "Arduino_HardwareServo.h", "HardwareServo_api.h",
                       "Servo.h", "Braccio.h"):
            (directory / header).touch()
        source = directory / "trace.cpp"
        source.write_text(stubs + f'\n#include "{sketch}"\n' + TRACE)
        binary = directory / "trace"
        subprocess.run([compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                        "-fsanitize=undefined", "-fno-sanitize-recover=all", "-I", str(directory),
                        str(source), "-o", str(binary)], check=True, timeout=30)
        result = subprocess.run([str(binary)], check=True, capture_output=True, text=True, timeout=10)
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    config, samples = rows[0], rows[1:]
    if not samples or not {0, 1, 2}.issubset({sample[1] for sample in samples}):
        raise RuntimeError("Simulation did not complete dancing, parking and scan-ready phases.")
    return {"source": "sketch/sketch.ino", "sha256": hashlib.sha256(sketch.read_bytes()).hexdigest(),
            "config": config, "approach_ms": 12000, "samples": samples}


def render(data):
    template = (ROOT / "tools/motion_preview.template.html").read_text()
    return template.replace("__MOTION_DATA__", json.dumps(data, separators=(",", ":")).replace("<", "\\u003c"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "docs/motion-preview.html")
    args = parser.parse_args()
    data = build_trace()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(render(data))
    print(f"Created {args.output} from {data['source']} ({data['sha256'][:12]}).")
    print(f"{len(data['samples'])} simulated samples; no board, camera, or attendance access.")


if __name__ == "__main__":
    main()
