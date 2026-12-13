"""The preview must reflect the real sketch trace and preserve excluded/fixed joints."""

import importlib.util
import json
import math
from pathlib import Path
import shutil
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("motion_preview", ROOT / "tools/motion_preview.py")
preview = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preview)


class MotionPreviewTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("c++"), "A C++ compiler is required for the offline trace")
    def test_real_trace_reaches_keyframes_then_settles_without_moving_fixed_joints(self):
        data = preview.build_trace()
        config, samples = data["config"], data["samples"]
        self.assertEqual(config["enabled"][0], 0)
        self.assertEqual(config["calibrated"], 0)
        self.assertEqual(samples[0][0], 0)
        self.assertTrue(all(a[0] < b[0] for a, b in zip(samples, samples[1:])))
        self.assertTrue(all(len(sample[2]) == 6 for sample in samples))
        self.assertTrue(all(math.isfinite(angle) for sample in samples for angle in sample[2]))
        self.assertTrue(any(not float(angle).is_integer() for sample in samples for angle in sample[2]),
                        "The exported trace must retain fractional interpolated commands.")
        self.assertGreater(config["frame_ms"], config["step_ms"])
        self.assertGreater(config["park_ms"], config["step_ms"])
        for joint in range(6):
            angles = [sample[2][joint] for sample in samples]
            self.assertGreaterEqual(min(angles), config["minimum"][joint])
            self.assertLessEqual(max(angles), config["maximum"][joint])
            configured = [config["scan"][joint]] + [config["scan"][joint] + frame[joint]
                                                   for frame in config["offsets"]]
            self.assertGreaterEqual(min(angles), min(configured) - 0.0001)
            self.assertLessEqual(max(angles), max(configured) + 0.0001)
            if not config["enabled"][joint] or all(frame[joint] == 0 for frame in config["offsets"]):
                self.assertEqual(set(angles), {config["scan"][joint]})
        for offset in config["offsets"]:
            pose = [angle + delta for angle, delta in zip(config["scan"], offset)]
            self.assertTrue(any(sample[1] == 0 and sample[2] == pose for sample in samples))
        ready = [sample for sample in samples if sample[1] == 2]
        self.assertTrue(ready)
        self.assertGreaterEqual(ready[0][0], data["approach_ms"] + config["park_ms"] + config["settle_ms"])
        self.assertTrue(all(sample[2] == config["scan"] for sample in ready))
        self.assertEqual(samples[-1][1], 2)
        rendered = preview.render(data)
        embedded = rendered.split('<script id="motion-data" type="application/json">', 1)[1].split('</script>', 1)[0]
        self.assertEqual(json.loads(embedded), data)
        self.assertNotIn("__MOTION_DATA__", rendered)


if __name__ == "__main__":
    unittest.main()
