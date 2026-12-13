"""One-shot dance controller checks without camera, network or motor access."""

from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
import commission_dance


class CommissionDanceTests(unittest.TestCase):
    def test_one_dance_requires_preflight_and_each_stage_then_stops(self):
        calls, prompts, states = [], [], iter((4, 4, 5, 6, 9))
        def call(name, **kwargs):
            calls.append((name, kwargs["timeout"]))
            if name == "commission_timing_only":
                return False
            return next(states) if name == "commission_state" else True
        answers = iter(("PREPARE", "OPEN", "EXERCISE"))
        def confirm(prompt):
            prompts.append(prompt)
            stage = next(answers)
            self.assertTrue(prompt.endswith(f"Type {stage}: "))
            return stage
        bridge = SimpleNamespace(call=call)
        output = io.StringIO()
        with patch.object(commission_dance, "preflight") as preflight, \
                patch.object(commission_dance.time, "sleep") as sleep, \
                patch.object(commission_dance.time, "monotonic", side_effect=[0, 31, 32, 33, 34, 34.9]), \
                redirect_stdout(output):
            commission_dance.run_test(bridge, "/dev/video0", confirm)
        preflight.assert_called_once_with(bridge, "/dev/video0")
        self.assertEqual([name for name, _ in calls[:4]],
                         ["commission_timing_only", "commission_prepare", "commission_open", "commission_exercise"])
        self.assertEqual(calls.count(("commission_exercise", 15)), 1)
        self.assertEqual(calls.count(("commission_alive", 2)), 4)
        self.assertEqual(calls[-1], ("commission_stop", 2))
        self.assertEqual(sleep.call_count, 4)
        sleep.assert_called_with(0.2)
        self.assertIn("M1 excluded", prompts[-1])
        self.assertIn("three fluid", prompts[-1])
        self.assertIn("eased transitions", prompts[-1])
        self.assertIn("Three-cycle fluid dance sequence completed once", output.getvalue())

    def test_every_failure_stops_without_replaying_uncertain_motion(self):
        for failure in ("preflight", "prepare_cancel", "open_cancel", "exercise_cancel", "refused",
                        "uncertain", "stopped", "invalid_state", "unsupported_state", "deadline", "heartbeat", "interrupt"):
            with self.subTest(failure=failure):
                calls = []
                def call(name, **kwargs):
                    calls.append(name)
                    if name == "commission_timing_only":
                        return False
                    if name == "commission_exercise":
                        if failure == "uncertain":
                            raise TimeoutError("Unknown command outcome")
                        if failure == "refused":
                            return False
                    if name == "commission_state":
                        if failure == "interrupt":
                            raise KeyboardInterrupt()
                        if failure == "unsupported_state":
                            return 7
                        return 4 if failure == "heartbeat" else True if failure == "invalid_state" else 10
                    return False if name == "commission_alive" and failure == "heartbeat" else True
                answers = iter("cancel" if failure == f"{stage.lower()}_cancel" else stage
                               for stage in ("PREPARE", "OPEN", "EXERCISE"))
                with patch.object(commission_dance, "preflight", side_effect=RuntimeError("No camera")
                                  if failure == "preflight" else None), \
                        patch.object(commission_dance.time, "monotonic", side_effect=[0, 35]
                                     if failure == "deadline" else None, return_value=0), \
                        redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    with self.assertRaises((RuntimeError, TimeoutError, KeyboardInterrupt)) as error:
                        commission_dance.run_test(SimpleNamespace(call=call), confirm=lambda _: next(answers))
                    if failure == "deadline":
                        self.assertIn("35 seconds", str(error.exception))
                self.assertEqual(calls[-1], "commission_stop")
                self.assertEqual(calls.count("commission_stop"), 1)
                self.assertLessEqual(calls.count("commission_exercise"), 1)
                if failure in ("preflight", "prepare_cancel", "open_cancel", "exercise_cancel"):
                    self.assertNotIn("commission_exercise", calls)
                if failure in ("preflight", "prepare_cancel"):
                    self.assertNotIn("commission_prepare", calls)

    def test_timing_audit_requires_disconnected_supply_and_reads_stats_after_complete(self):
        calls, prompts, states = [], [], iter((4, 9))
        stats = (100, 20, 35, 2200, 2)
        def call(name, *args, **kwargs):
            calls.append((name, args))
            if name == "commission_state":
                return next(states)
            if name == "commission_timing":
                return stats[args[0]]
            return True
        def confirm(prompt):
            prompts.append(prompt)
            return ("PREPARE", "OPEN", "EXERCISE")[len(prompts) - 1]
        bridge, output = SimpleNamespace(call=call), io.StringIO()
        with patch.object(commission_dance, "preflight") as preflight, \
                patch.object(commission_dance.time, "sleep"), \
                patch.object(commission_dance.time, "monotonic", return_value=0), redirect_stdout(output):
            commission_dance.run_test(bridge, "/dev/video0", confirm, timing_only=True)
        preflight.assert_called_once_with(bridge, "/dev/video0")
        for prompt, stage in zip(prompts, ("PREPARE", "OPEN", "EXERCISE")):
            self.assertTrue(prompt.endswith(f"Type {stage}: "))
        for prompt in prompts[1:]:
            self.assertIn("KEEP the servo barrel supply DISCONNECTED", prompt)
            self.assertNotIn("Connect the verified", prompt)
        self.assertEqual(calls.count(("commission_exercise", ())), 1)
        self.assertEqual(calls[-7:], [("commission_state", ())] +
                         [("commission_timing", (metric,)) for metric in range(5)] + [("commission_stop", ())])
        self.assertIn("average=22.00 ms, over_30_ms=2", output.getvalue())
        self.assertIn("not physical movement", output.getvalue())
        self.assertNotIn("scan pose reached", output.getvalue())

    def test_firmware_identity_and_timing_counter_failures_stop_without_retry(self):
        cases = [(False, True, None), (True, False, None), (True, 1, None), (True, "missing", None)]
        cases += [(True, True, stats) for stats in (
            (0, 0, 0, 0, 0), (1, 20, 20, 20, True), (1, 20, 20, 20, -1),
            (2, 30, 20, 50, 0), (2, 20, 30, 70, 0), (2, 20, 30, 50, 3), "missing")]
        for requested, identity, stats in cases:
            with self.subTest(requested=requested, identity=identity, stats=stats):
                calls = []
                def call(name, *args, **kwargs):
                    calls.append(name)
                    if name == "commission_timing_only":
                        if identity == "missing":
                            raise RuntimeError("Unknown method")
                        return identity
                    if name == "commission_timing":
                        if stats == "missing":
                            raise RuntimeError("Unknown method")
                        return stats[args[0]]
                    return 9 if name == "commission_state" else True
                answers = iter(("PREPARE", "OPEN", "EXERCISE"))
                with patch.object(commission_dance, "preflight") as preflight, \
                        patch.object(commission_dance.time, "monotonic", return_value=0), \
                        redirect_stdout(io.StringIO()):
                    with self.assertRaises(RuntimeError):
                        commission_dance.run_test(SimpleNamespace(call=call), confirm=lambda _: next(answers),
                                                  timing_only=requested)
                self.assertEqual(calls[-1], "commission_stop")
                self.assertEqual(calls.count("commission_stop"), 1)
                self.assertLessEqual(calls.count("commission_exercise"), 1)
                if identity is not requested:
                    preflight.assert_not_called()
                    self.assertNotIn("commission_prepare", calls)

    def test_entry_uses_five_minute_transport_with_commission_heartbeat(self):
        entry = Mock(return_value=0)
        with patch.dict(sys.modules, {"commission_app": SimpleNamespace(main=entry)}):
            with self.assertRaises(SystemExit) as result:
                runpy.run_path(commission_dance.__file__, run_name="__main__")
        self.assertEqual(result.exception.code, 0)
        self.assertEqual(entry.call_args.kwargs, {"heartbeat": "commission_alive", "seconds": 300})
        self.assertEqual(entry.call_args.args[0].__name__, "run_test")


if __name__ == "__main__":
    unittest.main()
