import unittest

from contracts import rejection, valid_target


def sample():
    # Neutral palm, unit orientation for synthetic robot, open pinch ratio .60
    return dict(session="demo", stream="cam", frame=3, seq=4, calibration=1,
                decoded_ms=1000, action="target",
                target=dict(xyz_m=[.28, 0, .13], quat_xyzw=[0, 0, 0, 1], gripper_rad=.725))


def hand():
    uv = [[.5, .5, 0.] for _ in range(21)]
    uv[9] = [.5, .35, 0.]
    world = [[0., 0., 0.] for _ in range(21)]
    world[5], world[17] = [.04, .05, 0], [-.04, .05, 0]
    world[9], world[8] = [0, .08, 0], [.048, 0, 0]
    return dict(tracked=True, arm=[[.5, .5, 0, 1]]*3, uv=uv, world=world, hands=1, label="Right")


class ContractTests(unittest.TestCase):
    def test_gate(self):
        def check(**changes):
            return rejection(sample() | changes, "demo", "cam", 1, 3, 2, 1100)
        self.assertIsNone(check())
        self.assertEqual(check(decoded_ms=599), "expired")
        self.assertEqual(check(frame=2), "duplicate")
        self.assertEqual(check(seq=3), "duplicate")
        self.assertEqual(check(stream="old"), "wrong_owner")
        self.assertEqual(check(calibration=0), "wrong_calibration")
        self.assertFalse(valid_target(sample()["target"] | {"gripper_rad": float("nan")}))
