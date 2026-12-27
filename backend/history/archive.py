"""Append-only Motion JPEG and JSONL tracks. One index entry joins all three."""
import json
import shutil
from contextlib import ExitStack
from pathlib import Path


LIMIT = 256 * 1024 * 1024
RESERVE = 256 * 1024 * 1024
TRACKS = ("samples.jsonl", "camera.mjpg", "robot.mjpg")


def encode(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False).encode("utf8") + b"\n"


class Archive:
    def __init__(self, root, recording_id, session_id, limit=LIMIT):
        self.directory = Path(root) / str(recording_id)
        self.directory.mkdir(parents=True)
        self.limit = limit
        self.index = []
        self.size = 0
        self.stream = None
        self.session = session_id
        self.files = ExitStack()
        with ExitStack() as opened:
            self.tracks = [opened.enter_context((self.directory / name).open("xb"))
                           for name in TRACKS]
            self.events = opened.enter_context((self.directory / "events.jsonl").open("xb"))
            self.manifest("recording", "", 0)
            self.files = opened.pop_all()

    def check_space(self, size):
        if self.size + size > self.limit:
            raise OSError("recording_limit")
        if shutil.disk_usage(self.directory).free < RESERVE + size:
            raise OSError("low_disk_space")

    def event(self, at_ms, payload):
        data = encode({"at_ms": at_ms, "payload": payload})
        self.check_space(len(data))
        self.events.write(data)
        self.size += len(data)

    def append(self, telemetry, camera, robot):
        frame = telemetry["frame"]
        timestamp = telemetry["decoded_ms"]
        if telemetry["session"] != self.session:
            raise ValueError("session_mismatch")
        if self.index:
            last = self.index[-1]
            if (telemetry["stream"] != self.stream or frame <= last["frame"]
                    or timestamp < last["decoded_ms"]):
                raise ValueError("out_of_order")
        else:
            self.stream = telemetry["stream"]
        if not camera or not robot:
            raise ValueError("missing_image")
        parts = (encode(telemetry), camera, robot)
        size = sum(map(len, parts))
        self.check_space(size)
        offsets = []
        for track, part in zip(self.tracks, parts):
            offsets.append([track.tell(), len(part)])
            track.write(part)
        # Only publish a frame once every track has accepted its bytes.
        self.size += size
        self.index.append({"ms": timestamp - (self.index[0]["decoded_ms"] if self.index else timestamp),
                           "frame": frame, "decoded_ms": timestamp, "offsets": offsets})

    def manifest(self, state, reason, dropped):
        for track in [*self.tracks, self.events]:
            track.flush()
        manifest = {"version": 1, "session": self.session, "stream": self.stream,
                    "state": state, "reason": reason, "dropped": dropped,
                    "tracks": list(TRACKS), "events": "events.jsonl",
                    "size_bytes": self.size, "index": self.index}
        pending = self.directory / "manifest.tmp"
        pending.write_bytes(encode(manifest))
        pending.replace(self.directory / "manifest.json")


def read_frame(root, recording_id, entry):
    parts = []
    for name, (offset, length) in zip(TRACKS, entry["offsets"], strict=True):
        with (Path(root) / str(recording_id) / name).open("rb") as f:
            f.seek(offset)
            part = f.read(length)
            if len(part) != length:
                raise OSError("incomplete_recording")
            parts.append(part)
    telemetry, camera, robot = parts
    return json.loads(telemetry), camera, robot
