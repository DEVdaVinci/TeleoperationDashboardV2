import tempfile
import uuid
from pathlib import Path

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
        self.assertEqual(history[0]["calibration"], {"scale": 0.48})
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
