"""Real PyAV/aiortc decode plus camera authorization and queue ownership."""
import asyncio
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "settings")

from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription, VideoStreamTrack
from av import VideoFrame
from channels.routing import URLRouter
from channels.security.websocket import OriginValidator
from channels.testing import WebsocketCommunicator
from django.urls import path

from media import Camera, LatestFrames

application = OriginValidator(URLRouter([path("ws/camera/", Camera.as_asgi())]),
                              ["http://localhost:5173"])


class Generated(VideoStreamTrack):
    async def recv(self):
        pts, clock = await self.next_timestamp()
        frame = VideoFrame(160, 120, "yuv420p")
        frame.pts, frame.time_base = pts, clock
        for index, plane in enumerate(frame.planes):
            plane.update(bytes([120 if index == 0 else 128]) * plane.buffer_size)
        return frame


class StreamingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        frames = self.frames = asyncio.Queue()
        self.owner = SimpleNamespace(closing=False, camera_lost=AsyncMock())

        async def observe(n, stamp, rgb, stats):
            await frames.put((n, stamp, rgb, stats))

        self.owner.process = observe
        station = SimpleNamespace(claim_camera=Mock(side_effect=[self.owner, None]))
        self.claim = station.claim_camera
        modules = patch.dict(sys.modules, station=station)
        modules.start()
        self.addCleanup(modules.stop)

    async def connect(self, origin=b"http://localhost:5173", expected=True):
        ws = WebsocketCommunicator(application, "/ws/camera/", headers=[(b"origin", origin)])
        ws.scope["session"] = SimpleNamespace(session_key="browser")
        self.assertEqual((await ws.connect())[0], expected)
        self.addAsyncCleanup(ws.disconnect, timeout=5)
        return ws

    async def authenticate(self):
        ws = await self.connect()
        await ws.send_json_to({"token": "camera"})
        self.assertEqual((await ws.receive_json_from())["type"], "ready")
        self.claim.assert_called_once_with("camera", "browser")
        return ws

    async def test_reject_wrong_origin(self):
        await self.connect(b"https://elsewhere.example", False)
        self.claim.assert_not_called()

    async def test_role_token_is_single_use(self):
        await self.authenticate()
        other = await self.connect()
        await other.send_json_to({"token": "camera"})
        self.assertEqual((await other.receive_output())["code"], 4403)
        self.assertFalse(self.owner.camera.closed)

    async def test_invalid_signaling_then_ping(self):
        ws = await self.authenticate()
        for data in ("{", "[]", "null", "0" * 100001):
            await ws.send_to(text_data=data)
            self.assertEqual((await ws.receive_json_from())["type"], "error")
        await ws.send_json_to({"type": "ping", "nonce": "probe"})
        self.assertEqual(await ws.receive_json_from(), {"type": "pong", "nonce": "probe"})


    async def test_report_specific_failure_phase(self):
        queue = LatestFrames()
        with patch("media.now_ms", return_value=queue.started + 20_100):
            self.assertIn("TURN", queue.failure("failed"))
            self.assertIn("did not connect", queue.failure("connecting"))
            self.assertIn("no frames decoded", queue.failure("connected"))
            queue.last = queue.started + 20_050
            self.assertIsNone(queue.failure("connected"))
            queue.last = queue.started + 100
            self.assertIn("stalled", queue.failure("connected"))

    async def test_source_end_releases_stream_consumers(self):
        await self.authenticate()
        camera = self.owner.camera
        camera.peer = SimpleNamespace(connectionState="connected", close=AsyncMock())
        source = Generated()
        source.stop()
        camera.error = AsyncMock()
        camera.close = AsyncMock()
        async with asyncio.timeout(2):
            await camera.stream(source)
        camera.close.assert_awaited_once_with(code=1011)
        self.assertIn("input ended", camera.error.await_args.args[0])

    async def test_overwrite_only_waiting_frame(self):
        source = Generated()
        queue = LatestFrames()
        task = asyncio.create_task(queue.pump(source))
        try:
            async with asyncio.timeout(3):
                while queue.decoded < 5:
                    await asyncio.sleep(.02)
            self.assertEqual(queue.waiting.qsize(), 1)
            self.assertEqual(queue.dropped, queue.decoded - 1)
            self.assertEqual(queue.waiting.get_nowait()[0], queue.decoded)
        finally:
            source.stop()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_decode_real_offer_and_release_peer(self):
        ws = await self.authenticate()
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.addAsyncCleanup(peer.close)
        peer.addTransceiver(Generated(), direction="sendonly")
        await peer.setLocalDescription(await peer.createOffer())
        offer = {"type": "offer", "request_id": "synthetic", "sdp": peer.localDescription.sdp}
        await ws.send_json_to(offer)
        answer = await ws.receive_json_from(timeout=5)
        self.assertEqual((answer["type"], answer["request_id"]), ("answer", "synthetic"))
        await peer.setRemoteDescription(RTCSessionDescription(answer["sdp"], "answer"))
        async with asyncio.timeout(12):
            previous = 0
            for _ in range(4):
                frame, stamp, rgb, stats = await self.frames.get()
                self.assertGreater(frame, previous)
                previous = frame
                self.assertGreater(stamp, 0)
                self.assertEqual(rgb.shape, (120, 160, 3))
                self.assertAlmostEqual(float(rgb.mean()), 120, delta=5)
                self.assertEqual(stats["input_size"], [160, 120])
            await ws.send_json_to(offer)
            while (message := await ws.receive_json_from(timeout=2))["type"] == "stats":
                continue
            self.assertIn("One offer", message["message"])
        await ws.disconnect(timeout=5)
        self.owner.camera_lost.assert_awaited_once()
        self.assertTrue(self.owner.camera.task.done())
        self.assertEqual(self.owner.camera.peer.connectionState, "closed")
