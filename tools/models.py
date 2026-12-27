"""Stage only verified SO-101 and MediaPipe bundles for a read-only models mount."""
import argparse
from hashlib import sha256
from pathlib import Path
from urllib.request import urlopen

ROBOT = ("https://raw.githubusercontent.com/google-deepmind/mujoco_menagerie/"
         "0b8773ab17a2472e819ac366cd9f73d4df352435/robotstudio_so101/")
BUCKET = "https://storage.googleapis.com/mediapipe-models/"
TASKS = {
    "hand.task": "hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task",
    "pose.task": "pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task",
}


def stage(directory, source=None):
    manifest = Path(__file__).with_suffix(".sha256")
    for line in manifest.read_text(encoding="utf-8-sig").splitlines():
        digest, name = line.split()
        destination = directory / name
        if destination.exists():
            if sha256(destination.read_bytes()).hexdigest() != digest:
                raise ValueError(f"Unexpected existing {name}. Verify and relocate it before retrying.")
            continue
        if source:
            content = (source / name).read_bytes()
        else:
            url = BUCKET + TASKS[name] if name in TASKS else ROBOT + name
            with urlopen(url, timeout=60) as response:
                content = response.read()
        if sha256(content).hexdigest() != digest:
            raise ValueError(f"SHA256 mismatch for {name}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(".partial")
        temporary.write_bytes(content)
        temporary.replace(destination)
    print("Verified SO-101, meshes, Hand Landmarker and Pose Landmarker Lite.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="Use existing files instead of downloading")
    parser.add_argument("--directory", type=Path, default=Path("models"))
    args = parser.parse_args()
    stage(args.directory, args.source)
