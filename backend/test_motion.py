"""Synthetic contracts, with real physics and blank-camera checks when staged."""
import unittest
from unittest.mock import patch
from threading import Event

import cv2
import numpy as np

from contracts import MAX_AGE, now_ms, valid_target
from motion import MODEL_DIR, Mapper, Vision, WristLock, match
from robot import Robot
from test_contracts import hand


class MappingTests(unittest.TestCase):
    def setUp(self):
        self.mapper = Mapper()
        self.neutral = [.28, 0., .13]
        self.mapper.calibrate(hand(), self.neutral, [0, 0, 0, 1])

    def test_neutral_pinch_release(self):
        result = self.mapper.map(hand())
        np.testing.assert_allclose(result["xyz_m"], self.neutral)
        self.assertAlmostEqual(result["gripper_rad"], .725)
        obs = hand()
        obs["world"][8] = obs["world"][4]
        self.assertLess(self.mapper.map(obs)["gripper_rad"], .5)
        obs["world"][8] = [.11, 0., 0.]
        self.assertGreater(self.mapper.map(obs)["gripper_rad"], .8)

    def test_reduced_translation_gain(self):
        slow = Mapper(.5)
        slow.calibrate(hand(), self.neutral, [0, 0, 0, 1])
        observation = hand()
        for landmark in observation["uv"]:
            landmark[0] -= .1
        self.assertAlmostEqual(slow.map(observation)["xyz_m"][1], -.04608 * .46 * .5)

    def test_both_sides_use_raw_axes(self):
        for side in ("Left", "Right"):
            obs = hand()
            obs["label"] = side
            self.mapper.calibrate(obs, self.neutral, [0, 0, 0, 1])
            for p in obs["uv"]:
                p[0] -= .1
                p[1] -= .1
            moved = self.mapper.map(obs)
            np.testing.assert_allclose(moved["xyz_m"], [.28, -.04608 * .46, .13 + .03888 * .46])
            obs["uv"][9][1] -= .02
            self.assertGreater(self.mapper.map(obs)["xyz_m"][0], .28)

    def test_rotation_and_missing(self):
        obs = hand()
        obs["world"] = [[-y, x, z] for x, y, z in obs["world"]]
        turned = self.mapper.map(obs)
        self.assertTrue(valid_target(turned))
        self.assertGreater(abs(turned["quat_xyzw"][0]), .05)
        with self.assertRaises(ValueError):
            self.mapper.map(obs | dict(tracked=False))

    def test_distinguish_wrists_and_reject_ambiguity(self):
        arm = hand()["arm"]
        both = [[.2, .51], [.52, .52]]
        self.assertEqual(match(arm, both, .5625), 1)
        self.assertIsNone(match(arm, [[.53, .5], [.48, .5]], .5625))
        self.assertIsNone(match(arm, [[.8, .3]], .5625))


class AssociationTests(unittest.TestCase):
    def setUp(self):
        self.lock = WristLock()
        self.arm = hand()["arm"]

    def select(self, stamp, arm=None, wrists=None, labels=None, side="Right", opposite=None):
        return self.lock.select(self.arm if arm is None else arm, opposite,
                                [[.5, .5]] if wrists is None else wrists,
                                [(side, .97)] if labels is None else labels, side, .5625, stamp)

    def test_cropped_elbow_and_shoulder_keep_wrist_match(self):
        cropped = [[.5, 1.1, 0., .1], [.3, 1.4, 0., .1], self.arm[2]]
        for side in ("Left", "Right"):
            self.assertEqual(self.select(1, arm=cropped, side=side), (0, "wrist"))
            self.assertEqual(self.select(2, arm=cropped, side=side,
                                         wrists=[[.61, .5]])[1], "wrist_far")
            self.assertEqual(self.select(3, arm=cropped, side=side,
                                         labels=[(side, .7)])[1], "low_confidence")

    def test_short_continuity_does_not_renew_itself(self):
        for side in ("Left", "Right"):
            self.assertEqual(self.select(0, arm=[], side=side), (None, "body_missing"))
            self.assertEqual(self.select(10, side=side), (0, "wrist"))
            self.assertEqual(self.select(110, arm=[], side=side), (0, "continuity"))
            hidden = self.arm[:2] + [[.45, .43, 0., .2]]
            self.assertEqual(self.select(310, arm=hidden, side=side), (0, "continuity"))
            self.assertEqual(self.select(311, arm=[], side=side), (None, "stale"))
            self.assertEqual(self.select(315, arm=[], side=side), (None, "body_missing"))

    def test_continuity_requires_confident_anchor_and_monotonic_stamp(self):
        self.assertEqual(self.select(100, labels=[("Right", .65)]), (0, "wrist"))
        self.assertEqual(self.select(150, arm=[]), (None, "body_missing"))
        self.assertEqual(self.select(200), (0, "wrist"))
        self.assertEqual(self.select(200, arm=[]), (None, "stale"))

    def test_ambiguity_and_loss_clear_the_anchor(self):
        for changes, reason in [
            (dict(wrists=[]), "hand_missing"),
            (dict(wrists=[[.51, .52], [.10, .52]], labels=[("Right", .95), ("Left", .95)]),
             "ambiguous"),
            (dict(opposite=[.47, .51, 0., .93]), "ambiguous"),
            (dict(labels=[("Left", .99)]), "hand_conflict"),
            (dict(labels=[("Right", .89)]), "low_confidence"),
            (dict(side="Left"), "body_missing"),
            (dict(wrists=[[.57, .5]]), "wrist_far"),
            (dict(wrists=[[float("nan"), .5]]), "invalid_landmarks"),
        ]:
            with self.subTest(reason=reason):
                self.assertEqual(self.select(100), (0, "wrist"))
                self.assertEqual(self.select(200, arm=[], **changes), (None, reason))
                self.assertEqual(self.select(250, arm=[]), (None, "body_missing"))

    def test_distinct_and_crossed_hands(self):
        both = [[.1, .6], [.49, .5]]
        labels = [("Left", .96), ("Right", .93)]
        self.assertEqual(self.select(1, wrists=both, labels=labels), (1, "wrist"))
        self.assertEqual(self.select(2, wrists=both, labels=labels[::-1]), (None, "hand_conflict"))
        self.assertEqual(self.select(3, wrists=both, labels=[labels[1]]*2), (None, "ambiguous"))
        self.assertEqual(self.select(4, opposite=[.49, .5, 0, .8]), (None, "ambiguous"))
        self.assertEqual(self.select(5, opposite=[.41, .5, 0, .8]), (0, "wrist"))
        self.assertEqual(self.select(6, wrists=[[.48, .5], [.52, .5]], labels=labels),
                         (None, "ambiguous"))


@unittest.skipUnless((MODEL_DIR / "so101.xml").exists(), "stage models first")
class PhysicsTests(unittest.TestCase):
    def setUp(self):
        self.robot = Robot()
        self.addCleanup(self.robot.close)
        self.start = self.robot.state()
        self.target = {k: self.start[k] for k in ("xyz_m", "quat_xyzw")}
        self.target["gripper_rad"] = 1.35

    def test_measured_motion_and_hold(self):
        self.robot.apply(self.target | {"xyz_m": [.24, -.075, .19]})
        self.robot.step(.075)
        feedback = self.robot.state()
        self.assertLess(feedback["xyz_m"][1], -.005)
        self.assertGreater(feedback["joints_rad"][5], .66)
        self.robot.hold()
        self.robot.step(.2)
        np.testing.assert_allclose(self.robot.state()["controls_rad"], feedback["joints_rad"])
        with self.assertRaises(ValueError):
            self.robot.apply(self.target | {"gripper_rad": 4})
        self.assertTrue(self.robot.held)

    def test_unreachable_target_preserved_and_limited(self):
        target = self.target | {"xyz_m": [.46, -.21, .4]}
        self.robot.apply(target)
        self.robot.step(.5)
        feedback = self.robot.state()
        self.assertTrue(feedback["limited"])
        np.testing.assert_allclose(self.robot.request, target["xyz_m"])
        self.assertGreater(feedback["position_error_mm"], 38)
        q = np.array(feedback["controls_rad"])
        bounds = self.robot.model.jnt_range
        self.assertTrue(np.all((q >= bounds[:, 0]) & (q <= bounds[:, 1])))

    def test_robot_jpeg_and_operator_view(self):
        data = self.robot.render()
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(image.shape, (288, 448, 3))
        self.assertGreater(image.std(), 10)
        self.assertGreater(self.robot.renderer.scene.camera[0].forward[0], .8)
        self.robot.apply(self.target | {"xyz_m": [.2, -.09, .18]})
        self.robot.step(.25)
        self.assertNotEqual(self.robot.render(), data)

    def test_home_framing_and_workspace_markers(self):
        jpeg = self.robot.render()
        image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        # SO-101's yellow mesh should fill ~70% of the operator view at home.
        blue, green, red = cv2.split(image)
        rows, cols = np.where((red > 135) & (green > 100) & (blue < 85))
        self.assertTrue(.67 < np.ptp(rows) / image.shape[0] < .76)
        self.assertAlmostEqual(np.mean(cols) / image.shape[1], .5, delta=.04)

        # A far +Y request is on the left and a far -Y request on the right.
        # Check directly on the overlay to avoid JPEG-dependent color tolerances.
        for side in (-1, 1):
            request = np.array([.41, side * .25, .41])
            self.robot.render(self.start, request)
            overlay = np.zeros_like(image)
            self.robot.markers(overlay, self.robot.renderer.scene, request, self.start["xyz_m"])
            y, x = np.where(overlay[:, :, 2] == 255)
            self.assertGreater(y.min(), 0)
            self.assertGreater(side * (overlay.shape[1] / 2 - np.mean(x)), 10)
            self.assertTrue(np.any(overlay[:, :, 1] == 235))

    def test_render_matches_detached_feedback(self):
        measured, request = self.robot.state(), self.robot.request.copy()
        jpeg = self.robot.render(measured, request)
        self.robot.apply(self.target | {"xyz_m": [.2, -.09, .18]})
        self.robot.step(.25)
        self.assertEqual(jpeg, self.robot.render(measured, request))
        self.assertNotEqual(jpeg, self.robot.render())

    def test_watchdog_runs_during_blocked_render_and_pipe(self):
        from simulator import run

        robot = self.robot
        expired = Event()
        original_hold = robot.hold
        commands = iter(["neutral", "arm", "observe", "arm", "observe", None])
        boundaries = []
        seq = 0

        def signal_hold():
            was_moving = not robot.held
            original_hold()
            if was_moving:
                expired.set()

        def verify_hold(stage):
            if not expired.wait(MAX_AGE / 1000 + 1):
                raise AssertionError("missed expiry during " + stage)
            boundaries.append(stage)
            expired.clear()

        class SlowPipe:
            def recv(self):
                nonlocal seq
                action = next(commands)
                if action is None:
                    return None
                seq += 1
                return dict(session="demo", stream="cam", action=action, calibration=1,
                            seq=seq, frame=seq, decoded_ms=now_ms(), target=target,
                            render=seq == 3)

            def send(self, reply):
                state, _ = reply
                if seq == 4:
                    verify_hold("pipe")

            def close(self):
                pass

        def slow_render(state, request):
            if state.get("applied_seq") == 2:
                verify_hold("render")
                # Snapshot and JPEG must still describe the same instant.
                self.assertEqual(state["state"], "ARMED")
                self.assertTrue(robot.held)
            return b"jpeg"

        target = self.target
        with patch("robot.Robot", return_value=robot), patch.object(robot, "hold", signal_hold), \
                patch.object(robot, "render", slow_render):
            run(SlowPipe(), "demo", "cam")
        self.assertEqual(boundaries, ["render", "pipe"])

    def test_blank_image_has_no_target(self):
        vision = Vision()
        self.addCleanup(vision.close)
        for stamp, side in enumerate(["Left", "Right"]):
            obs = vision.process(np.zeros((360, 640, 3), np.uint8), stamp + 1, side)
            self.assertFalse(obs["tracked"])
            self.assertEqual(obs["uv"], [])
