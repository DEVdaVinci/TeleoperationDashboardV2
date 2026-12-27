"""Stateful raw-camera tracking and neutral-relative SO-101 control."""
import os
from pathlib import Path

import cv2
import numpy as np
import mujoco as mj

from contracts import Observation, Target

MODEL_DIR = Path(os.environ.get("MODEL_DIR", "/models"))
AXES = np.array([[0., 0., -1.], [1., 0., 0.], [0., -1., 0.]])
PALM = [0, 5, 9, 13, 17]


def unit(vector):
    norm = np.linalg.norm(vector)
    if not np.isfinite(norm) or norm < 1e-7:
        raise ValueError("degenerate palm")
    return vector / norm


def palm(world):
    y = unit(world[9] - world[0])
    z = unit(np.cross(world[5] - world[17], y))
    return np.column_stack((np.cross(y, z), y, z))


def quaternion(matrix):
    q = np.empty(4)
    mj.mju_mat2Quat(q, matrix.flatten())
    return q


def matrix_from_xyzw(xyzw):
    flat = np.empty(9)
    mj.mju_quat2Mat(flat, np.roll(xyzw, 1).astype(float))
    return flat.reshape(3, 3)


def rotation_vector(matrix):
    vector = np.empty(3)
    mj.mju_quat2Vel(vector, quaternion(matrix), 1.)
    return vector


def match(arm, wrists, aspect):
    """Raw image wrist proximity, including ambiguous and wrong-side rejection."""
    if not wrists or min(arm[2][3], arm[0][3]) < .4:
        return None
    distances = np.linalg.norm((np.asarray(wrists) - arm[2][:2]) * [1., aspect], axis=1)
    index = int(np.argmin(distances))
    if not distances[index] < .16 or np.count_nonzero(distances < distances[index] + .025) > 1:
        return None
    return index


class Vision:
    """One pair of CPU VIDEO estimators per stream. Caller serializes process/close."""

    def __init__(self):
        import mediapipe as mp

        self.mp = mp
        vision = mp.tasks.vision
        self.hand = vision.HandLandmarker.create_from_options(vision.HandLandmarkerOptions(
            base_options=mp.tasks.BaseOptions(model_asset_path=str(MODEL_DIR / "hand.task")),
            running_mode=vision.RunningMode.VIDEO, num_hands=2))
        try:
            self.pose = vision.PoseLandmarker.create_from_options(vision.PoseLandmarkerOptions(
                base_options=mp.tasks.BaseOptions(model_asset_path=str(MODEL_DIR / "pose.task")),
                running_mode=vision.RunningMode.VIDEO))
        except Exception:
            self.hand.close()
            raise

    def close(self):
        self.hand.close()
        self.pose.close()

    def process(self, rgb, timestamp_ms, side) -> Observation:
        if side not in ("Right", "Left"):
            raise ValueError("select Right or Left")
        height, width = rgb.shape[:2]
        aspect = height / width
        if width > 960:
            rgb = cv2.resize(rgb, (960, round(960 * aspect)))
        image = self.mp.Image(image_format=self.mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb))
        hands = self.hand.detect_for_video(image, timestamp_ms)
        body = self.pose.detect_for_video(image, timestamp_ms)
        result = dict(tracked=False, arm=[], uv=[], world=[], hands=len(hands.hand_landmarks),
                      label=None, local=[], camera=[], depth_mode="approximate", aspect=aspect)
        if not body.pose_landmarks:
            return result
        start = 12 if side == "Right" else 11
        arm = [[p.x, p.y, p.z, p.visibility] for p in body.pose_landmarks[0][start:17:2]]
        result["arm"] = arm
        wrists = [[hand[0].x, hand[0].y] for hand in hands.hand_landmarks]
        index = match(arm, wrists, aspect)
        if index is None:
            return result

        def xyz(landmarks):
            return np.array([[p.x, p.y, p.z] for p in landmarks])

        uv = xyz(hands.hand_landmarks[index])
        world = xyz(hands.hand_world_landmarks[index])
        result["label"] = hands.handedness[index][0].category_name
        if result["label"] != side or not np.isfinite(world).all() or not np.isfinite(uv).all():
            return result
        try:
            palm(world)
        except ValueError:
            return result
        # Camera coordinates are an estimate at 65.6% image-width focal length.
        # Wrist-relative landmarks stay separate from this translation.
        local = world - world[0]
        span = np.linalg.norm((uv[PALM, :2] - uv[0, :2]) * [1., aspect], axis=1).max()
        depth = .656 * np.linalg.norm(local[PALM], axis=1).max() / max(span, 1e-5)
        wrist = np.array([uv[0, 0] - .5, (uv[0, 1] - .5) * aspect, .656]) * depth / .656
        result.update(tracked=True, uv=uv.tolist(), world=world.tolist(),
                      local=local.tolist(), camera=(local + wrist).tolist())
        return result


def pixels(obs):
    return np.asarray(obs["uv"])[:, :2] * [960., 960. * obs.get("aspect", 9/16)]


def span(pix):
    return np.linalg.norm(pix[PALM] - pix[0], axis=1).max()


class Mapper:
    """Establish a new neutral against the measured site for each rearm."""

    def __init__(self, gain=1.0):
        self.gain = gain
        self.origin = None

    def calibrate(self, obs: Observation, xyz_m, quat_xyzw):
        if not obs["tracked"]:
            raise ValueError("untracked")
        self.neutral = palm(np.asarray(obs["world"]))
        pix = pixels(obs)
        self.center = pix[9]
        self.length = span(pix)
        self.base = matrix_from_xyzw(quat_xyzw)
        self.origin = np.asarray(xyz_m, dtype=float)
        self.position = self.origin.copy()
        self.rotation = self.base.copy()
        self.opening = None

    def map(self, obs: Observation) -> Target:
        if not obs["tracked"] or self.origin is None:
            raise ValueError("neutral required")
        pix = pixels(obs)
        world = np.asarray(obs["world"])
        dx, dy = pix[9] - self.center
        delta = np.array([.0026 * (span(pix) - self.length), .00048 * dx, -.00072 * dy])
        # Keep the full workspace request visible. IK reports unreachable poses.
        goal = np.clip(self.origin + self.gain * delta, [.08, -.25, .015], [.41, .25, .41])
        self.position += np.clip(.46 * (goal - self.position), -.025, .025)
        desired = AXES @ palm(world) @ self.neutral.T @ AXES.T @ self.base
        rot = rotation_vector(self.rotation.T @ desired)
        if np.linalg.norm(rot) < 2.35:
            q = quaternion(self.rotation)
            mj.mju_quatIntegrate(q, rot, min(.33, .20 / max(np.linalg.norm(rot), 1e-8)))
            self.rotation = matrix_from_xyzw(np.roll(q, -1))
        width = np.linalg.norm(world[5] - world[17])
        gap = np.linalg.norm(world[4] - world[8]) / max(width, 1e-7)
        opening = float(np.clip((gap - .15) / .9, 0, 1) * 1.45)
        if self.opening is None:
            self.opening = opening
        else:
            self.opening += .55 * (opening - self.opening)
        return dict(xyz_m=self.position.tolist(),
                    quat_xyzw=np.roll(quaternion(self.rotation), -1).tolist(),
                    gripper_rad=self.opening)
