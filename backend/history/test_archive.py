import json
import tempfile
import unittest
import uuid
from pathlib import Path

from contracts import now_ms
from test_contracts import hand, sample
from .archive import Archive, read_frame


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.recording = uuid.uuid4()
        self.store = Archive(self.root, self.recording, "demo")
        self.addCleanup(self.store.files.close)

    def test_manifest_and_saved_data_roundtrip(self):
        first = sample() | {"observation": hand()}
        second = first | {"frame": 9, "decoded_ms": 1158, "target": None}
        self.store.append(first, b"camera1", b"robot1")
        self.store.event(110, {"type": "ack", "seq": 1})
        self.store.append(second, b"camera2", b"robot2")
        self.store.manifest("complete", "", 4)
        self.store.files.close()
        folder = self.root / str(self.recording)
        manifest = json.loads((folder / "manifest.json").read_bytes())
        self.assertEqual(manifest["dropped"], 4)
        self.assertEqual(json.loads((folder / "events.jsonl").read_bytes())["at_ms"], 110)
        self.assertEqual([i["ms"] for i in manifest["index"]], [0, 158])
        self.assertEqual(read_frame(self.root, self.recording, manifest["index"][1]),
                         (second, b"camera2", b"robot2"))
        (folder / "robot.mjpg").write_bytes(b"robot1")
        with self.assertRaises(OSError):
            read_frame(self.root, self.recording, manifest["index"][1])

    def test_invalid_and_over_limit_frames_do_not_advance_index(self):
        cmd = sample() | {"decoded_ms": now_ms()}
        self.store.append(cmd, b"image", b"sim")
        size = self.store.size
        for changes in ({"frame": 0}, {"stream": "other"}, {"session": "other"},
                        {"frame": 4, "decoded_ms": cmd["decoded_ms"] - 1}):
            with self.assertRaises(ValueError):
                self.store.append(cmd | changes, b"image", b"sim")
        self.store.limit = size
        with self.assertRaisesRegex(OSError, "recording_limit"):
            self.store.append(cmd | {"frame": 4}, b"image", b"sim")
        self.assertEqual(len(self.store.index), 1)
        self.assertEqual(self.store.size, size)
