import unittest

from contracts import MAX_AGE
from simulator import Interlock
from test_contracts import sample


class Double:
    def hold(self):
        self.goal = None

    def apply(self, target):
        self.goal = target


class SimulatorTests(unittest.TestCase):
    def setUp(self):
        self.robot = Double()
        self.gate = Interlock(self.robot, "demo", "cam")
        self.assertFalse(self.send(1, "neutral"))
        self.assertFalse(self.send(2, "arm"))

    def send(self, seq, action, **overrides):
        cmd = dict(sample(), action=action, seq=seq, frame=seq)
        cmd.update(overrides)
        return self.gate.accept(cmd, 1100)

    def test_backend_death(self):
        self.gate.tick(1001 + MAX_AGE)
        self.assertIsNone(self.robot.goal)
        self.assertEqual(self.gate.reason, "expired")
        self.assertEqual(self.send(3, "target"), "arm_required")

    def test_resume_checks_freshness_then_waits_for_a_new_target(self):
        self.assertEqual(self.send(3, "resume"), "neutral_required")
        self.assertFalse(self.send(4, "hold", reason="directions_changed"))
        self.assertEqual(self.send(5, "resume", frame=2), "duplicate")
        self.assertEqual(self.send(6, "resume", decoded_ms=1), "expired")
        self.assertIsNone(self.robot.goal)
        self.assertFalse(self.send(7, "resume"))
        self.assertEqual(self.gate.state, "ARMED")
        self.assertIsNone(self.robot.goal)
        self.assertFalse(self.send(8, "target"))
        self.assertEqual(self.robot.goal, sample()["target"])

    def test_stop_latch(self):
        self.send(3, "stop")
        self.assertEqual(self.send(4, "arm"), "stopped")
        self.assertEqual(self.send(5, "resume"), "stopped")
        self.assertIsNone(self.robot.goal)
        self.send(6, "reset")
        self.assertEqual(self.gate.state, "HOLD")
        self.assertEqual(self.send(7, "resume"), "neutral_required")
        self.assertEqual(self.send(8, "arm"), "neutral_required")

    def test_bad_inputs(self):
        for changes, reason in [({"decoded_ms": 1}, "expired"), ({"frame": 2}, "duplicate"),
                                ({"target": None}, "invalid_target"),
                                ({"calibration": 0}, "wrong_calibration")]:
            self.setUp()
            self.assertEqual(self.send(3, "target", **changes), reason)
            self.assertIsNone(self.robot.goal)
            self.assertFalse(self.send(4, "arm"))
            self.assertEqual(self.send(4, "target"), "duplicate")

    def test_competitor(self):
        self.assertEqual(self.send(3, "target", session="intruder"), "wrong_owner")
        self.assertEqual(self.gate.seq, 2)
