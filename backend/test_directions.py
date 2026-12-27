"""Direction contracts in raw webcam pixels and robot-base meters."""
import unittest
from itertools import product

import numpy as np

from motion import MODEL_DIR, Mapper
from robot import Robot
from test_contracts import hand


ORIGIN = np.array([.28, 0., .13])
IDENTITY = [0., 0., 0., 1.]


def pose(side, *, closer=0, right=0, up=0, turn=0, pinch=False):
    """Mirror hand anatomy, never operator travel. Anchor zoom at the middle MCP."""
    obs = hand()
    obs["label"] = side
    world = np.asarray(obs["world"])
    if side == "Left":
        world[:, 0] *= -1
    if pinch:
        world[8] = world[4]
    c, s = np.cos(turn), np.sin(turn)
    world = world @ np.array([[c, s, 0.], [-s, c, 0.], [0., 0., 1.]])
    obs["world"] = world.tolist()
    # A larger 80 px wrist-to-MCP span simulates approaching the webcam.
    # Operator right and up both decrease unmirrored image coordinates.
    points = (world - world[9]) * ((80 + closer) / .08)
    points[:, 0] = (480 - right + points[:, 0]) / 960
    points[:, 1] = (240 - up - points[:, 1]) / 540
    obs["uv"] = points.tolist()
    return obs


def calibrated(side, invert=None, gain=1.):
    mapper = Mapper(gain)
    if invert is not None:
        mapper.invert = invert
    mapper.calibrate(pose(side), ORIGIN, IDENTITY)
    return mapper


class DirectionTests(unittest.TestCase):
    def test_isolated_moves_both_ways(self):
        # Orthogonal inputs and their signed, unsmoothed displacements.
        moves = [("closer", 10, .026), ("right", 80, -.0384), ("up", 50, .036)]
        for side, direction, inverted in product(("Left", "Right"), (-1, 1), (False, True)):
            for axis, (key, pixels, meters) in enumerate(moves):
                with self.subTest(side=side, direction=direction, key=key, inverted=inverted):
                    obs = pose(side, **{key: direction * pixels})
                    mapper = calibrated(side)
                    if inverted:
                        mapper.invert = {k: i == axis for i, k in enumerate("xyz")}
                    target = mapper.map(obs)
                    sign = -1 if inverted else 1
                    expected = ORIGIN.copy()
                    expected[axis] += direction * sign * .46 * meters
                    np.testing.assert_allclose(target["xyz_m"], expected, atol=1e-10)

    def test_combinations_preserve_rotation_and_pinch(self):
        for side, flags in product(("Left", "Right"), product((False, True), repeat=3)):
            with self.subTest(side=side, flags=flags):
                mapper = calibrated(side, dict(zip("xyz", flags)), gain=.5)
                baseline = mapper.map(pose(side))
                self.assertAlmostEqual(baseline["gripper_rad"], .725)
                obs = pose(side, closer=10, right=80, up=50, turn=.4, pinch=True)
                step = .5 * np.array([.026, -.0384, .036]) * np.where(flags, -1, 1)
                for n in (1, 2):
                    result = mapper.map(obs)
                    np.testing.assert_allclose(result["xyz_m"], ORIGIN + (1 - .54**n) * step)
                    # Rotation around camera Z maps to -X regardless of which hand moved.
                    angle = -.4 * (1 - .67**n)
                    rotation = [np.sin(angle / 2), 0., 0., np.cos(angle / 2)]
                    np.testing.assert_allclose(result["quat_xyzw"], rotation, atol=1e-10)
                    self.assertAlmostEqual(result["gripper_rad"], .725 * .45**n)

    def test_inversion_precedes_asymmetric_workspace_limits(self):
        mapper = calibrated("Left", dict(x=True, y=True, z=True))
        far = pose("Left", closer=80, right=180, up=200)
        previous = ORIGIN
        for _ in range(36):
            actual = np.array(mapper.map(far)["xyz_m"])
            self.assertLessEqual(abs(actual - previous).max(), .02500001)
            previous = actual
        np.testing.assert_allclose(actual, [.08, .0864, .015], atol=1e-8)

    @unittest.skipUnless((MODEL_DIR / "so101.xml").exists(), "stage models first")
    def test_default_directions_in_rendered_camera(self):
        robot = Robot()
        self.addCleanup(robot.close)
        robot.render()
        camera = robot.renderer.scene.camera[0]
        right = np.cross(camera.forward, camera.up)
        for side in ("Left", "Right"):
            for move, view_axis in ((dict(closer=10), camera.forward), (dict(right=80), right),
                                    (dict(up=50), camera.up)):
                with self.subTest(side=side, move=move):
                    target = calibrated(side).map(pose(side, **move))
                    self.assertGreater((np.asarray(target["xyz_m"]) - ORIGIN) @ view_axis, .005)
