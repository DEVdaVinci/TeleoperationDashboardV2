"""Exercise measured tool travel and held joint control using CPU MuJoCo."""
import unittest
from itertools import product
from unittest.mock import patch

import mujoco as mj
import numpy as np

from control import Controller
from motion import MODEL_DIR, Mapper
from robot import HOME, Robot
from simulator import Interlock
from test_directions import pose


class FixedStation:
    """Run the real interlock without rendering, wall-clock jitter or IPC."""

    def __init__(self, robot):
        self.robot = robot
        self.gate = Interlock(robot, "demo", "cam")
        self.delay = 0.

    def request(self, command):
        error = ""
        # The production clock continues stepping under gravity even in Hold.
        self.robot.step(self.delay)
        if command["action"] != "observe":
            error = self.gate.accept(command, 1000)
        state = self.robot.state()
        state.update(state=self.gate.state, reason=self.gate.reason, rejected=error)
        return state, b""


@unittest.skipUnless((MODEL_DIR / "so101.xml").exists(), "stage models first")
class DirectionSimulationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.robot = Robot()
        self.addCleanup(self.robot.close)

    def test_measured_directions_in_both_senses(self):
        # Compare equal periods of gravity and joint settling, changing only
        # the requested translation. Stay close to a reachable interior pose.
        def measured(side, flags, observation):
            robot = self.robot
            mj.mj_resetData(robot.model, robot.data)
            robot.data.qpos[:] = robot.data.ctrl[:] = HOME
            robot.remaining = 0.
            mj.mj_forward(robot.model, robot.data)
            robot.hold()
            state = robot.state()
            mapper = Mapper()
            mapper.invert = dict(zip("xyz", flags))
            mapper.calibrate(pose(side), state["xyz_m"], state["quat_xyzw"])
            robot.apply(mapper.map(observation))
            robot.step(.25)
            return np.asarray(robot.state()["xyz_m"])

        # Positive operator inputs advance +X, -Y, +Z in the base frame.
        moves = (("closer", 12, 1), ("right", 65, -1), ("up", 43, 1))
        for side in ("Left", "Right"):
            reference = measured(side, (False,) * 3, pose(side))
            for flags, sense in product(product((False, True), repeat=3), (-1, 1)):
                for axis, (key, pixels, sign) in enumerate(moves):
                    with self.subTest(side=side, flags=flags, key=key, sense=sense):
                        moved = measured(side, flags, pose(side, **{key: pixels * sense}))
                        delta = moved[axis] - reference[axis]
                        self.assertGreater(delta * sense * sign * (-1 if flags[axis] else 1), .002)

    @patch("control.now_ms", return_value=1000)
    async def test_resume_uses_measured_non_home_joints(self, clock):
        robot = self.robot
        station = FixedStation(robot)
        controller = Controller("demo", "cam", station, Mapper())

        async def track(observation):
            for _ in range(3):
                await controller.update(controller.frame + 1, 1000, observation)

        await track(pose("Left"))
        self.assertFalse(await controller.action("follow"))
        await track(pose("Left", right=100, up=35))
        robot.step(.25)
        self.assertGreater(np.linalg.norm(robot.data.qpos[:5] - HOME[:5]), .05)
        self.assertFalse(await controller.directions(dict(x=False, y=True, z=False)))
        self.assertEqual(station.gate.state, "HOLD")
        held = robot.data.qpos.copy()
        robot.step(.2)
        await track(pose("Left", closer=20, right=-100, pinch=True))
        np.testing.assert_allclose(robot.data.ctrl, held)
        self.assertEqual(station.gate.state, "HOLD")
        station.delay = .015
        self.assertFalse(await controller.action("resume"))
        measured = robot.data.qpos.copy()
        np.testing.assert_allclose(controller.mapper.origin, robot.state()["xyz_m"])
        self.assertEqual(station.gate.state, "ARMED")
        # An exact rebase must not let the IK home prior move any actuator.
        np.testing.assert_allclose(robot.goal, measured, atol=1e-8)
        robot.step(.005)
        np.testing.assert_allclose(robot.data.ctrl, measured, atol=1e-8)
        # The first stationary observation must not pull the five arm
        # actuators toward home. Pinch is free to change the jaw again.
        await controller.update(controller.frame + 1, 1000, pose("Left", closer=20, right=-100, pinch=True))
        np.testing.assert_allclose(robot.goal[:5], measured[:5], atol=1e-8)
        self.assertLess(robot.goal[5], measured[5])
