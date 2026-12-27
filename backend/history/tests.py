import json
import tempfile
import uuid
from pathlib import Path
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.test import Client, TransactionTestCase, override_settings

from test_contracts import hand, sample
from .models import Recording
from .service import open_session


class SavedSessionTests(TransactionTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        override = override_settings(RECORDING_ROOT=self.root)
        override.enable()
        self.addCleanup(override.disable)
        browser = self.client.session
        browser["operator"] = True
        browser.save()
        self.owner = browser.session_key
        self.saved = sample() | {"observation": hand(), "neutral": {"scale": 0.48},
                                 "settings": {"mode": "approximate"}}

    async def record(self, finish=True):
        recorder = await open_session("demo", self.owner, "Right", "synthetic")
        try:
            await recorder.sample(self.saved | {"frame": 1}, b"private", b"private")
            self.assertTrue(await recorder.start())
            self.assertFalse(await recorder.start())
            await recorder.sample(self.saved, b"camera", b"robot")
            await recorder.event({"type": "ack", "seq": 4})
            await recorder.sample(self.saved | {"frame": 5, "decoded_ms": 1173}, b"cam2", b"sim2")
            if finish:
                await recorder.finish()
        finally:
            await recorder.close()
        return recorder.status()

    def test_saved_tracks_index_and_permissions(self):
        result = async_to_sync(self.record)()
        self.assertEqual(result["state"], "complete")
        url = f"/api/recordings/{result['id']}/"
        history = self.client.get("/api/sessions/").json()
        self.assertEqual(history[0]["calibration"], {"id": 1, "scale": 0.48})
        self.assertEqual(history[0]["recordings"][0]["duration_ms"], 173)
        session = self.client.get("/api/sessions/demo/").json()
        self.assertEqual(session["events"][0]["payload"]["seq"], 4)
        self.assertEqual(self.client.get(url).json()["index"], [{"ms": 0, "frame": 3},
                                                               {"ms": 173, "frame": 5}])
        frame = self.client.get(url + "0/")
        self.assertEqual(frame.json()["telemetry"], self.saved)
        self.assertEqual(frame.json()["camera"], "data:image/jpeg;base64,Y2FtZXJh")
        self.assertIn("no-store", frame["Cache-Control"])
        self.assertEqual(self.client.get(url + "2/").status_code, 404)
        competitor = Client()
        other = competitor.session
        other["operator"] = True
        other.save()
        self.assertEqual(competitor.get("/api/sessions/").json(), [])
        for path in ("/api/sessions/demo/", url, url + "0/"):
            self.assertEqual(competitor.get(path).status_code, 404)
        (self.root / result["id"] / "camera.mjpg").unlink()
        self.assertEqual(self.client.get(url + "1/").status_code, 410)

    def test_disconnect_and_restart_mark_incomplete(self):
        result = async_to_sync(self.record)(finish=False)
        self.assertEqual(result["reason"], "disconnected")
        url = f"/api/recordings/{result['id']}/"
        Recording.objects.update(writer=uuid.uuid4(), state="recording", reason="")
        self.assertEqual(self.client.get(url).json()["reason"], "interrupted")
        self.assertEqual(self.client.get(url + "1/").json()["ms"], 173)

    @override_settings(RECORDING_LIMIT_BYTES=1)
    def test_size_limit(self):
        with self.assertLogs("history.service", level="ERROR"):
            result = async_to_sync(self.record)()
        self.assertEqual(result["reason"], "recording_limit")
        self.assertEqual(Recording.objects.get().state, "incomplete")

    def test_idle_settings_update_without_recalibration(self):
        async def update_params():
            recorder = await open_session("demo", self.owner, "Right", "synthetic")
            try:
                await recorder.sample(self.saved | {"neutral": None}, b"private", b"private")
            finally:
                await recorder.close()

        async_to_sync(update_params)()
        summary = self.client.get("/api/sessions/").json()[0]
        self.assertIsNone(summary["calibration"])
        self.assertEqual(summary["settings"], self.saved["settings"])

    def test_metadata_without_a_recording_excludes_raw_observations(self):
        async def live():
            recorder = await open_session("demo", self.owner, "Right", "synthetic")
            try:
                await recorder.sample(self.saved | {"neutral": {"frame": 3, "observation": hand()},
                                                    "settings": {"depth": "estimated"}}, b"private", b"private")
            finally:
                await recorder.close()

        async_to_sync(live)()
        history = self.client.get("/api/sessions/").json()[0]
        self.assertEqual(history["calibration"], {"id": 1, "frame": 3})
        self.assertEqual(history["settings"], {"depth": "estimated"})
        self.assertFalse(history["recordings"])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_live_checkpoint_and_two_takes(self):
        async def run():
            recorder = await open_session("demo", self.owner, "Right", "synthetic")
            try:
                for start in (1, 101):
                    self.assertTrue(await recorder.start())
                    for frame in range(start, start + 17):
                        await recorder.sample(self.saved | {"frame": frame, "decoded_ms": 1000 + 70*frame},
                                              b"camera", b"robot")
                    # A second start acts as a queue barrier, without finishing this take.
                    self.assertFalse(await recorder.start())
                    active = await Recording.objects.aget(id=recorder.status()["id"])
                    self.assertEqual(len(active.index), 16)
                    self.assertEqual(active.index[-1]["frame"], start + 15)
                    self.assertTrue(await recorder.finish())
            finally:
                await recorder.close()

        async_to_sync(run)()
        recordings = Recording.objects.order_by("started_at")
        self.assertEqual(len(recordings), 2)
        for row, first in zip(recordings, (1, 101), strict=True):
            manifest = json.loads((self.root / str(row.pk) / "manifest.json").read_bytes())
            self.assertEqual(manifest["index"], row.index)
            self.assertEqual(manifest["size_bytes"], row.size_bytes)
            self.assertEqual(manifest["state"], "complete")
            self.assertEqual(len(row.index), 17)
            self.assertEqual(row.index[0]["ms"], 0)
            self.assertEqual(row.index[-1]["ms"], 1120)
            response = self.client.get(f"/api/recordings/{row.pk}/16/").json()
            self.assertEqual(response["telemetry"]["frame"], first + 16)

    def test_low_disk_keeps_last_playable_frame(self):
        async def run():
            recorder = await open_session("demo", self.owner, "Right", "synthetic")
            try:
                self.assertTrue(await recorder.start())
                await recorder.sample(self.saved, b"camera", b"robot")
                self.assertFalse(await recorder.start())
                with patch("history.archive.shutil.disk_usage") as usage:
                    usage.return_value.free = 0
                    await recorder.sample(self.saved | {"frame": 4}, b"missing", b"missing")
                    self.assertFalse(await recorder.finish())
            finally:
                await recorder.close()
            return recorder.status()

        with self.assertLogs("history.service", level="ERROR"):
            status = async_to_sync(run)()
        self.assertEqual(status["reason"], "low_disk_space")
        row = Recording.objects.get()
        self.assertEqual(row.state, "incomplete")
        self.assertEqual(len(row.index), 1)
        self.assertEqual(self.client.get(f"/api/recordings/{row.pk}/0/").json()["telemetry"], self.saved)

    def test_failed_manifest_keeps_only_flushed_index(self):
        async def run():
            recorder = await open_session("demo", self.owner, "Right", "synthetic")
            try:
                self.assertTrue(await recorder.start())
                await recorder.sample(self.saved, b"first", b"robot")
                self.assertFalse(await recorder.start())
                await recorder.sample(self.saved | {"frame": 4}, b"second", b"robot")
                with patch("history.archive.Archive.manifest", side_effect=OSError("disk full")):
                    self.assertFalse(await recorder.finish())
            finally:
                await recorder.close()

        with self.assertLogs("history.service", level="ERROR"):
            async_to_sync(run)()
        row = Recording.objects.get()
        self.assertEqual(row.state, "incomplete")
        self.assertEqual(row.reason, "write_failed")
        self.assertEqual(len(row.index), 1)
        self.assertEqual(self.client.get(f"/api/recordings/{row.pk}/0/").json()["telemetry"], self.saved)
