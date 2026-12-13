"""Mocked host checks for one ordered five-joint commissioning sequence."""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
import commission_joints


class CommissionJointsTests(unittest.TestCase):
    def test_sequence_runs_each_joint_once_and_stops(self):
        calls = []
        bridge = SimpleNamespace(call=lambda name, *args, **kwargs: calls.append((name, args)) or True)
        answers = iter(("PREPARE", "OPEN", "EXERCISE"))
        with patch.object(commission_joints, "preflight") as preflight:
            commission_joints.run_test(bridge, camera="/dev/video0", confirm=lambda _: next(answers))
            preflight.assert_called_once_with(bridge, "/dev/video0")
        self.assertEqual(calls, [("commission_prepare", ()), ("commission_open", ()),
                                *[("commission_joint", (i,)) for i in range(1, 6)],
                                ("commission_stop", ())])

    def test_joint_failure_stops_and_never_runs_later_joints(self):
        for failure in (False, TimeoutError("RPC outcome uncertain")):
            calls = []
            def call(name, *args, **kwargs):
                calls.append((name, args))
                if name == "commission_joint" and args == (2,):
                    if isinstance(failure, Exception):
                        raise failure
                    return failure
                return True
            answers = iter(("PREPARE", "OPEN", "EXERCISE"))
            with self.subTest(failure=failure), patch.object(commission_joints, "preflight"):
                with self.assertRaises((RuntimeError, TimeoutError)):
                    commission_joints.run_test(SimpleNamespace(call=call), confirm=lambda _: next(answers))
            self.assertEqual(calls, [("commission_prepare", ()), ("commission_open", ()),
                                    ("commission_joint", (1,)), ("commission_joint", (2,)),
                                    ("commission_stop", ())])

    def test_cancel_and_expiry_stop_before_any_joint(self):
        for cancel in (False, True):
            calls = []
            bridge = SimpleNamespace(call=lambda name, *args, **kwargs: calls.append((name, args)) or True)
            answers = iter(("PREPARE", "OPEN", "cancel" if cancel else "EXERCISE"))
            with self.subTest(cancel=cancel), patch.object(commission_joints, "preflight"), \
                    patch.object(commission_joints.time, "monotonic", side_effect=[0, 121]):
                with self.assertRaises((RuntimeError, TimeoutError)):
                    commission_joints.run_test(bridge, confirm=lambda _: next(answers))
            self.assertEqual(calls, [("commission_prepare", ()), ("commission_open", ()),
                                    ("commission_stop", ())])


if __name__ == "__main__":
    unittest.main()
