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


def in_frame(point):
    return all(0 <= value <= 1 for value in point[:2])


def wrist_distance(a, b, aspect):
    return np.hypot(a[0] - b[0], (a[1] - b[1]) * aspect)


def match(arm, wrists, aspect):
    """Only the selected pose wrist is required to associate a raw-camera hand."""
    if not wrists or not arm or not in_frame(arm[2]) or arm[2][3] < .4:
        return None
    distances = np.array([wrist_distance(w, arm[2], aspect) for w in wrists])
    index = int(np.argmin(distances))
    if not distances[index] < .16 or np.count_nonzero(distances < distances[index] + .025) > 1:
        return None
    return index


class WristLock:
    """Bridge brief pose failures with current hand measurements, never an old pose."""

    def __init__(self):
        self.confirmed = None

    def select(self, arm, opposite, wrists, labels, side, aspect, stamp):
        # Consume the anchor. Restore it only for an accepted association, so
        # any loss, conflict or ambiguity forces a fresh wrist match.
        previous, self.confirmed = self.confirmed, None
        if not wrists:
            return None, "hand_missing"
        if not np.isfinite(wrists).all():
            return None, "invalid_landmarks"

        visible = bool(arm and arm[2][3] >= .4)
        cropped = not arm or arm[0][3] < .4 or not in_frame(arm[0])
        if visible:
            if not in_frame(arm[2]):
                return None, "wrist_hidden"
            index = match(arm, wrists, aspect)
            if index is None:
                near = any(wrist_distance(w, arm[2], aspect) < .16 for w in wrists)
                return None, "ambiguous" if near else "wrist_far"
            if cropped and wrist_distance(wrists[index], arm[2], aspect) > .08:
                return None, "wrist_far"
        else:
            if previous is None or previous[0] != side:
                return None, "wrist_hidden" if arm else "body_missing"
            if not 0 < stamp - previous[1] <= 300:
                return None, "stale"
            if len(wrists) != 1:
                return None, "ambiguous"
            index = 0
            if wrist_distance(wrists[index], previous[2], aspect) > .06:
                return None, "wrist_far"

        wrist = wrists[index]
        if not in_frame(wrist):
            return None, "hand_outside"
        label, confidence = labels[index]
        if label != side:
            return None, "hand_conflict"
        if any(i != index and other[0] == side for i, other in enumerate(labels)):
            return None, "ambiguous"
        if opposite:
            # When two wrists are visible, require a clear winner by the same
            # margin as the hand-to-pose match. Without that evidence the
            # entire opposite wrist neighborhood is excluded.
            distance = wrist_distance(wrist, opposite, aspect)
            if not visible and distance < .16:
                return None, "ambiguous"
            if visible and opposite[3] >= .4 and distance < wrist_distance(wrist, arm[2], aspect) + .025:
                return None, "ambiguous"
        if not np.isfinite(confidence) or ((cropped or not visible) and confidence < .9):
            return None, "low_confidence"
        if not visible:
            self.confirmed = previous
            return index, "continuity"
        if confidence >= .9:
            self.confirmed = (side, stamp, wrist)
        return index, "wrist"


class Vision:
    """One pair of CPU VIDEO estimators per stream. Caller serializes process/close."""

    def __init__(self):
        import mediapipe as mp

        self.lock = WristLock()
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
                      label=None, local=[], camera=[], depth_mode="approximate", aspect=aspect,
                      association="none", tracking_reason="")
        opposite = None
        if body.pose_landmarks:
            start = 12 if side == "Right" else 11
            points = body.pose_landmarks[0]
            arm = [[p.x, p.y, p.z, p.visibility] for p in points[start:17:2]]
            other = points[27 - start]
            opposite = [other.x, other.y, other.z, other.visibility]
            if not np.isfinite(arm).all() or not np.isfinite(opposite).all():
                self.lock.confirmed = None
                result["tracking_reason"] = "invalid_landmarks"
                return result
            result["arm"] = arm
        wrists = [[hand[0].x, hand[0].y] for hand in hands.hand_landmarks]
        labels = [(entry[0].category_name, entry[0].score) for entry in hands.handedness]
        index, reason = self.lock.select(result["arm"], opposite, wrists, labels,
                                         side, aspect, timestamp_ms)
        if index is None:
            if len(labels) == 1:
                result["label"] = labels[0][0]
            result["tracking_reason"] = reason
            return result

        def xyz(landmarks):
            return np.array([[p.x, p.y, p.z] for p in landmarks])

        uv = xyz(hands.hand_landmarks[index])
        world = xyz(hands.hand_world_landmarks[index])
        result["label"] = labels[index][0]
        try:
            if not np.isfinite(world).all() or not np.isfinite(uv).all():
                raise ValueError
            palm(world)
        except ValueError:
            self.lock.confirmed = None
            result["tracking_reason"] = "invalid_landmarks"
            return result
        result["association"] = reason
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
        self.invert = {"x": False, "y": False, "z": False}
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
        # Raw camera coordinates: approaching increases span (+X), moving
        # right decreases image x (-Y), and moving up decreases image y (+Z).
        # The mirrored preview never enters this translation mapping.
        for index, axis in enumerate("xyz"):
            if self.invert[axis]:
                delta[index] *= -1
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
