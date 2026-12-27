"""One socket owns a receive-only WebRTC peer and a latest-frame queue."""
import asyncio
import json
import logging
import os

from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError
from channels.generic.websocket import AsyncJsonWebsocketConsumer

from contracts import now_ms

logger = logging.getLogger(__name__)


class LatestFrames:
    """Drain the decoder even while inference on the previous frame is busy."""

    def __init__(self):
        self.waiting = asyncio.Queue(maxsize=1)
        self.decoded = 0
        self.dropped = 0
        self.size = None
        self.started = now_ms()
        self.last = None

    async def pump(self, track):
        try:
            while True:
                frame = await track.recv()
                stamp = now_ms()
                self.decoded += 1
                self.last = stamp
                self.size = [frame.width, frame.height]
                if self.waiting.full():
                    self.waiting.get_nowait()
                    self.dropped += 1
                self.waiting.put_nowait((self.decoded, stamp, frame))
        except MediaStreamError:
            return

    def stats(self):
        now = now_ms()
        return {
            "decoded_frames": self.decoded,
            "dropped_waiting_frames": self.dropped,
            "input_size": self.size,
            "last_frame_age_ms": None if self.last is None else now - self.last,
            "decode_fps": round(self.decoded * 1000 / max(1, now - self.started), 2),
        }

    def failure(self, state):
        """Keep local capture failures distinct from relay and decoder failures."""
        if state in ("failed", "closed"):
            return "WebRTC peer closed or failed. Check TURN and reconnect."
        if self.last is None and now_ms() - self.started > 20_000:
            if state != "connected":
                return "WebRTC did not connect. Check TURN and reconnect."
            return "WebRTC connected but no frames decoded. Check the selected video source."
        if self.last is not None and now_ms() - self.last > 10_000:
            return "Decoded video stalled. Check the camera or clip and reconnect."
        return None

    async def consume(self, process):
        while True:
            number, stamp, frame = await self.waiting.get()
            rgb = await asyncio.to_thread(frame.to_ndarray, format="rgb24")
            stats = self.stats()
            stats["pts_ms"] = None if frame.pts is None else round(frame.pts * frame.time_base * 1000)
            await process(number, stamp, rgb, stats)


class Camera(AsyncJsonWebsocketConsumer):
    async def connect(self):
        self.owner = self.peer = self.task = None
        self.closed = False
        await self.accept()

    async def receive(self, text_data=None, bytes_data=None, **kwargs):
        try:
            if text_data is None or len(text_data) > 100_000:
                raise ValueError
            data = json.loads(text_data)
            if not isinstance(data, dict):
                raise ValueError
        except (ValueError, RecursionError):
            await self.error("Expected a JSON object under 100 KB.")
            return
        if self.owner is None:
            from station import claim_camera

            token = data.get("token")
            if isinstance(token, str) and 0 < len(token) <= 128:
                self.owner = claim_camera(token, self.scope["session"].session_key)
            if self.owner is None:
                await self.close(code=4403)
                return
            self.owner.camera = self
            password = os.environ.get("TURN_PASSWORD")
            await self.send_json({
                "type": "ready",
                "rtc_configuration": {
                    "iceServers": [{
                        "urls": "turn:127.0.0.1:3478?transport=tcp",
                        "username": "teleop", "credential": password,
                    }] if password else [],
                    "iceTransportPolicy": "relay" if password else "all",
                },
            })
        elif data.get("type") == "ping" and isinstance(data.get("nonce"), str):
            await self.send_json({"type": "pong", "nonce": data["nonce"]})
        elif data.get("type") == "offer":
            await self.offer(data.get("request_id"), data.get("sdp"))
        else:
            await self.error("Expected a ping or offer.")

    async def error(self, message):
        await self.send_json({"type": "error", "message": message})

    async def offer(self, request_id, sdp):
        if self.peer is not None:
            await self.error("One offer per camera. Reconnect to renegotiate.")
            return
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 100:
            await self.error("Missing offer ID.")
            return
        if not isinstance(sdp, str) or not sdp.startswith("v=0"):
            await self.error("Invalid SDP.")
            return
        peer = self.peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        tracks = []

        @peer.on("track")
        def incoming(track):
            tracks.append(track)

        try:
            async with asyncio.timeout(20):
                await peer.setRemoteDescription(RTCSessionDescription(sdp, "offer"))
                if len(tracks) != 1 or tracks[0].kind != "video" or peer.sctp:
                    raise ValueError("One video track required")
                await peer.setLocalDescription(await peer.createAnswer())
            if self.closed or self.owner.closing:
                return
            await self.send_json({"type": "answer", "request_id": request_id,
                                  "sdp": peer.localDescription.sdp})
            if not self.closed and not self.owner.closing:
                self.task = asyncio.create_task(self.stream(tracks[0]))
        except TimeoutError:
            await self.error("Camera answer timed out. Reconnect to the station.")
            await self.close(code=4408)
        except Exception:
            logger.warning("Camera negotiation failed")
            await self.error("Expected one video track and no audio or data channels.")
            await self.close(code=4400)

    async def stream(self, track):
        frames = LatestFrames()

        async def report():
            while True:
                await asyncio.sleep(1)
                state = self.peer.connectionState
                reason = frames.failure(state)
                if reason:
                    return reason
                await self.send_json({"type": "stats", "peer_state": state, **frames.stats()})

        tasks = [asyncio.create_task(work) for work in
                 (frames.pump(track), frames.consume(self.owner.process), report())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            reason = "Camera input ended. Check the selected video source."
            for task in done:
                reason = task.result() or reason
        except Exception:
            logger.exception("Camera processing failed")
            reason = "Frame processing failed. Check vision and simulator logs."
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        await self.error(reason)
        await self.close(code=4511)

    async def shutdown(self, *, disconnected=False):
        if self.closed:
            return
        self.closed = True
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.peer:
            await self.peer.close()
        if not disconnected:
            await self.close()

    async def disconnect(self, code):
        if not self.closed:
            await self.shutdown(disconnected=True)
            if self.owner:
                await self.owner.camera_lost()
