"""Direction edits against the real interlock, with deterministic sensor and jaw feedback."""
import asyncio
import unittest
from unittest.mock import Mock, patch

from control import Controller
from simulator import Interlock
from test_contracts import hand, sample


class Station:
    def __init__(self):
        self.gate = Interlock(self, "demo", "cam")
        self.commands = []
        self.pose = sample()["target"]
        self.goal = None

    def hold(self):
        self.goal = None

    def apply(self, target):
        self.goal = target

    def request(self, command):
        self.commands.append(command)
        error = "" if command["action"] == "observe" else self.gate.accept(command, 1000)
        return dict(state=self.gate.state, reason=self.gate.reason, rejected=error,
                    xyz_m=self.pose["xyz_m"], quat_xyzw=self.pose["quat_xyzw"],
                    joints_rad=[0.] * 5 + [self.pose["gripper_rad"]]), b""


class DirectionHoldTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        clock = patch("control.now_ms", return_value=1000)
        clock.start()
        self.addCleanup(clock.stop)
        self.sim = Station()
        self.default = dict(x=False, y=False, z=False)
        mapper = Mock(invert=self.default.copy(), length=50.)
        mapper.map.side_effect = lambda obs: sample()["target"]
        self.c = Controller("demo", "cam", self.sim, mapper)
        await self.track(3)
        self.assertEqual(await self.c.action("follow"), "")

    async def track(self, frames):
        for _ in range(frames):
            await self.c.update(self.c.frame + 1, 1000, hand())

    async def test_hold_fresh_reference_and_explicit_resume(self):
        self.sim.pose = dict(xyz_m=[.19, -.05, .2], quat_xyzw=[0., 0., .6, .8], gripper_rad=.25)
        change = self.default | {"x": True}
        self.assertEqual(await self.c.directions(change), "")
        self.assertEqual(self.sim.gate.state, "HOLD")
        self.assertEqual(self.sim.gate.reason, "directions_changed")
        self.assertIsNone(self.sim.commands[-1]["target"])
        self.assertIsNone(self.sim.goal)
        self.assertIsNone(self.c.neutral)
        self.assertTrue(self.c.resume_required)
        await self.track(2)
        self.assertEqual(await self.c.action("resume"), "stable_tracking_required")
        await self.c.directions(self.default)
        await self.track(3)
        self.assertTrue(self.c.resume_required)
        self.assertIsNone(self.sim.goal)
        self.assertEqual(await self.c.action("reset"), "stop_required")
        for action in ("neutral", "arm", "follow"):
            self.assertEqual(await self.c.action(action), "resume_required")
        self.assertEqual(await self.c.action("resume"), "")
        self.assertFalse(self.c.resume_required)
        self.assertEqual(await self.c.action("resume"), "resume_not_required")
        self.assertIsNone(self.sim.goal)
        self.assertEqual(self.c.target, self.sim.pose)
        self.assertEqual(self.c.mapper.opening, .25)

    async def test_same_mask_is_a_noop_and_stopped_stays_latched(self):
        seq = self.c.seq
        self.assertEqual(await self.c.directions(self.default), "")
        self.assertEqual(self.c.seq, seq)
        self.assertEqual(self.sim.gate.state, "ARMED")
        await self.c.action("stop")
        await self.c.directions(self.default | {"z": True})
        self.assertEqual(self.sim.gate.state, "STOPPED")
        await self.track(3)
        self.assertEqual(await self.c.action("follow"), "hold_required")
        self.assertEqual(await self.c.action("reset"), "")
        self.assertEqual(self.sim.gate.state, "HOLD")
        self.assertIsNone(self.sim.goal)
        self.assertEqual(self.c.mapper.invert, self.default | {"z": True})

    async def test_queued_updates_cannot_revive_a_pre_edit_target(self):
        mask = self.default | {"y": True}
        await asyncio.gather(self.c.directions(mask), self.track(4), self.c.action("arm"))
        mask["y"] = False
        self.assertTrue(self.c.mapper.invert["y"])
        self.assertEqual(self.sim.gate.state, "HOLD")
        self.assertIsNone(self.sim.goal)
        self.assertIsNone(self.c.target)

    async def test_rejected_hold_does_not_commit_new_directions(self):
        self.sim.gate.session = "other"
        self.assertEqual(await self.c.directions(self.default | {"x": True}), "wrong_owner")
        self.assertEqual(self.c.mapper.invert, self.default)
