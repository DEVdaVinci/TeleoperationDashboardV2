"""Read-only analysis of optional private 16:9 fixtures. Outputs aggregates only."""
import argparse
from pathlib import Path
import sys

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from motion import Mapper, PALM, Vision, pixels, span
from robot import Robot


def intrinsics(directory):
    corners = []
    for path in sorted(directory.glob("*.jpg")):
        image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if image is None or image.shape != (1080, 1920):
            continue
        flags = cv2.CALIB_CB_ADAPTIVE_THRESH | cv2.CALIB_CB_FAST_CHECK
        ok, points = cv2.findChessboardCorners(cv2.resize(image, (960, 540)), (9, 7), flags)
        if ok:
            corners.append(cv2.cornerSubPix(image, points * 2, (8, 8), (-1, -1),
                                            (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, .001)))
    if len(corners) < 5:
        raise ValueError("Need five or more 1920×1080 checkerboard views")
    grid = np.zeros((63, 3), np.float32)
    grid[:, :2] = np.indices((7, 9))[::-1].reshape(2, -1).T
    rms, camera, distortion, *_ = cv2.calibrateCamera([grid] * len(corners), corners, (1920, 1080), None, None)
    print("Boards", len(corners), "RMS px", round(rms, 3), "camera", camera, "distortion", distortion)
    return camera, distortion


def depth(obs, camera, distortion):
    world = np.array(obs["world"])[PALM]
    uv = pixels(obs)[PALM] * 2
    ok, r, t = cv2.solvePnP(world, uv, camera, distortion, np.zeros((3, 1)),
                            np.array([[0.], [0.], [.8]]), True, cv2.SOLVEPNP_ITERATIVE)
    if not ok or np.linalg.norm(r) >= .9:
        return None
    projected = cv2.projectPoints(world, r, t, camera, distortion)[0][:, 0]
    wrist_z = (cv2.Rodrigues(r)[0] @ world[0] + t[:, 0])[2]
    if not .15 < wrist_z < 2. or np.mean(np.linalg.norm(projected - uv, axis=1)) >= 10:
        return None
    return np.array([2.6 * span(pixels(obs)), -200 * wrist_z])


def audit(data, side, calibration):
    robot = Robot()
    mapper = Mapper()
    previous = None
    previous_ms = None
    adjacent = []
    errors = []
    labels = data["label"]
    print(side, "matched", sum(labels >= 0), "/", len(labels))
    windows = [(30000, 37000), (46000, 46500)] if side == "Right" else [(28000, 30000)]
    for start, end in windows:
        ids = (data["ms"] >= start) & (data["ms"] < end)
        print(start, end, "samples", sum(ids), "no hands", sum(data["hands"][ids] == 0),
              "label conflicts", sum(ids & (labels >= 0) & (labels != int(side == "Right"))))
    for i, stamp in enumerate(data["ms"]):
        if labels[i] < 0:
            continue
        obs = dict(tracked=True, uv=data["uv"][i], world=data["world"][i])
        if calibration:
            current = depth(obs, *calibration)
            if current is not None and previous is not None and stamp - previous_ms <= 100:
                adjacent.append(abs(current - previous))
            previous, previous_ms = current, stamp
        if labels[i] != int(side == "Right"):
            robot.hold()
            mapper = Mapper()
            continue
        if mapper.origin is None or stamp - last > 100:
            robot.hold()
            state = robot.state()
            mapper.calibrate(obs, state["xyz_m"], state["quat_xyzw"])
        robot.apply(mapper.map(obs))
        robot.step(1/15)
        feedback = robot.state()
        errors.append([feedback["position_error_mm"], feedback["rotation_error_deg"]])
        last = stamp
    robot.close()
    if adjacent:
        print("Absolute adjacent change mm, span vs PnP", len(adjacent), np.percentile(adjacent, [50, 90], axis=0))
    if errors:
        print("Offline target residuals mm/deg, p50/p90", len(errors), np.percentile(errors, [50, 90], axis=0))


def clip(path, side, start):
    cap = cv2.VideoCapture(str(path))
    cap.set(cv2.CAP_PROP_POS_MSEC, start)
    vision = Vision()
    try:
        matches = 0
        for i in range(20):
            ok, image = cap.read()
            if not ok:
                raise ValueError("Sample ends too early")
            obs = vision.process(cv2.cvtColor(image, cv2.COLOR_BGR2RGB),
                                 round(cap.get(cv2.CAP_PROP_POS_MSEC)), side)
            matches += int(obs["tracked"])
        print(side, "selected at offset", start, "ms", matches, "/20")
    finally:
        vision.close()
        cap.release()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("landmarks", type=Path, help="Folder with right.npz and left.npz")
    parser.add_argument("--boards", type=Path, help="Folder with 9×7 checkerboard photographs")
    parser.add_argument("--left", type=Path)
    parser.add_argument("--right", type=Path)
    args = parser.parse_args()
    calibration = intrinsics(args.boards) if args.boards else None
    for side, path, start in [("Right", args.right, 18000), ("Left", args.left, 15000)]:
        with np.load(args.landmarks / (side.lower() + ".npz")) as archive:
            audit(dict(archive), side, calibration)
        if path:
            clip(path, side, start)
