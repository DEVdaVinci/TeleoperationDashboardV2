"""Single local ASGI station. Serialize changes here, offload inference and storage."""
import asyncio
import json
import logging
import secrets
import struct
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs
from uuid import uuid4

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer

from contracts import ACTIONS, MAX_AGE, now_ms, valid_invert
from control import Controller
from history.service import open_session
from simulator import Simulator

log = logging.getLogger(__name__)
active = None


def claim(token, owner, role):
    if not active or active.closing or owner != active.owner or not token:
        return None
    if type(token) is not str or not token.isascii():
        return None
    if secrets.compare_digest(active.tokens.get(role, ""), token):
        del active.tokens[role]
        return active
    return None


def claim_camera(token, owner):
    return claim(token, owner, "camera")


class Preview(AsyncWebsocketConsumer):
    async def connect(self):
        self.operator = None
        self.pending = None
        await self.accept()

    async def receive(self, text_data=None, bytes_data=None):
        try:
            data = json.loads(text_data or "")
            if not self.operator:
                self.operator = claim(data["token"], self.scope["session"].session_key, "preview")
                if not self.operator:
                    raise ValueError
                self.operator.preview = self
            elif data["frame"] == self.pending:
                self.pending = None
            else:
                raise ValueError
        except (TypeError, ValueError, KeyError):
            await self.close(4403)

    async def publish(self, frame, camera, robot):
        if self.pending is None:
            self.sent_ms = now_ms()
            self.pending = frame
            header = json.dumps(dict(frame=frame, camera_bytes=len(camera))).encode()
            await self.send(bytes_data=struct.pack(">I", len(header)) + header + camera + robot)

    async def disconnect(self, code):
        if self.operator and not self.operator.closing:
            await self.operator.camera_lost()


class Worker:
    def __init__(self):
        from motion import Vision
        self.vision = Vision()
        self.stamp = 0

    def process(self, rgb, stamp, side):
        import cv2
        self.stamp = max(self.stamp + 1, stamp)
        inference_start = now_ms()
        observation = self.vision.process(rgb, self.stamp, side)
        pose_ms = now_ms() - inference_start
        success, encoded = cv2.imencode(".jpg", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR),
                                        [cv2.IMWRITE_JPEG_QUALITY, 80])
        if not success:
            raise ValueError("Camera encoding failed")
        return observation, encoded.tobytes(), pose_ms


class Operator(AsyncWebsocketConsumer):
    async def __call__(self, scope, receive, send):
        try:
            return await super().__call__(scope, receive, send)
        finally:
            await self.release()

    async def emit(self, **message):
        await self.send(text_data=json.dumps(message, separators=(",", ":"), allow_nan=False))

    async def connect(self):
        global active
        self.closing = self.lost = False
        self.owner = self.scope["session"].session_key
        authorized = await database_sync_to_async(self.scope["session"].get)("operator")
        query = parse_qs(self.scope["query_string"].decode("ascii", "replace"))
        self.side = query.get("side", [""])[0]
        self.source = query.get("source", [""])[0]
        gain = query.get("gain", ["1"])[0]
        if (not self.owner or not authorized
                or self.side not in ("Left", "Right") or self.source not in ("webcam", "clip")
                or gain not in ("0.5", "0.75", "1")):
            await self.close(4403)
            return
        await self.accept()
        # A tab can reconnect while the old owner is finalizing a recording.
        for _ in range(30):
            if not active or not (active.closing or active.lost):
                break
            await asyncio.sleep(.1)
        if active:
            await self.emit(type="busy", reason="Another tab owns this station. Click Disconnect there before connecting here.")
            await self.close(4409)
            return
        active = self
        self.session, self.stream = str(uuid4()), str(uuid4())
        self.tokens = {role: secrets.token_urlsafe(24) for role in ("camera", "preview")}
        self.camera = self.preview = self.recorder = self.sim = self.worker = self.monitor = None
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.client_seq = 0
        self.started = now_ms()
        self.last_state = None
        try:
            from motion import Mapper
            self.recorder = await open_session(self.session, self.owner, self.side, self.source)
            self.sim = Simulator(self.session, self.stream)
            self.control = Controller(self.session, self.stream, self.sim, Mapper(float(gain)))
            response, worker = await asyncio.gather(
                asyncio.to_thread(self.sim.response, 35),
                asyncio.get_running_loop().run_in_executor(self.pool, Worker),
                return_exceptions=True)
            if isinstance(worker, BaseException):
                raise worker
            self.worker = worker
            if isinstance(response, BaseException):
                raise response
            robot, _ = response
            self.control.robot.update(robot)
            await self.emit(type="ready", session=self.session, stream=self.stream, **self.tokens)
            self.control.last_tick = now_ms()
            self.monitor = asyncio.create_task(self.watch())
        except Exception:
            log.exception("Station startup failed")
            await self.emit(type="error", reason="Check model setup and simulator logs")
            await self.close(4511)
            await self.release()

    async def watch(self):
        while not self.closing:
            await asyncio.sleep(.2)
            if self.closing or self.lost:
                return
            if not self.sim.process.is_alive() or self.control.failed:
                self.lost = True
                await self.emit(type="error", reason="Simulator unavailable")
                await self.close(4511)
                return
            if getattr(self, "started", 0) and self.control.frame == 0 and now_ms() - self.started > 70000:
                await self.camera_lost("camera_start_timeout")
                return
            if now_ms() - self.control.last_tick > 3500:
                await self.camera_lost("operator_timeout")
                return
            if self.preview and self.preview.pending is not None and now_ms() - self.preview.sent_ms > 1500:
                await self.camera_lost("preview_timeout")
                return
            if self.control.robot["state"] == "ARMED" and (
                    now_ms() - self.control.decoded_ms > MAX_AGE or
                    now_ms() - self.control.last_tick > 1500):
                reason = "operator_timeout" if now_ms()-self.control.last_tick > 1500 else "camera_timeout"
                await self.control.action("hold", reason)
                await self.emit(type="state", state=self.control.robot["state"],
                                reason=self.control.robot["reason"])

    async def receive(self, text_data=None, bytes_data=None):
        if self.lost or self.closing:
            return
        started = now_ms()
        try:
            if not text_data or len(text_data) > 512:
                raise ValueError
            data = json.loads(text_data)
            if data == {"type": "tick"}:
                self.control.last_tick = now_ms()
                await self.emit(type="pong")
                return
            seq, action = data["seq"], data["action"]
            fields = {"action", "seq"}
            if action == "directions":
                fields.add("invert")
                if not valid_invert(data.get("invert")):
                    raise ValueError
            if (set(data) != fields or action not in ACTIONS
                    or type(seq) is not int or not self.client_seq < seq < 2**53):
                raise ValueError
        except (TypeError, ValueError, KeyError):
            await self.emit(type="ack", ok=False, reason="invalid_or_duplicate")
            return
        self.client_seq = seq
        if action in ("follow", "resume", "arm") and (not self.camera or not self.preview or
                (self.preview.pending is not None and now_ms() - self.preview.sent_ms > 1500)):
            error = "preview_unavailable"
        elif action == "directions":
            error = await self.control.directions(data["invert"])
        elif action in ("record", "finish"):
            method = self.recorder.start if action == "record" else self.recorder.finish
            error = "" if await method() else "recording_unavailable"
        else:
            error = await self.control.action(action)
        ack = dict(type="ack", seq=seq, action=action, ok=not error, reason=error,
                   frame=self.control.frame, applied_seq=self.control.robot.get("applied_seq", 0),
                   invert=self.control.mapper.invert.copy(), resume_required=self.control.resume_required,
                   state=self.control.robot["state"], ack_ms=now_ms() - started,
                   recording=self.recorder.status())
        await self.recorder.event(ack)
        await self.emit(**ack)

    async def process(self, frame, decoded_ms, rgb, stats):
        start = now_ms()
        obs, camera, pose_ms = await asyncio.get_running_loop().run_in_executor(
            self.pool, self.worker.process, rgb, decoded_ms, self.side)
        pose_end = now_ms()
        if self.closing or self.lost:
            return
        control = self.control
        rejected, image = await control.update(frame, decoded_ms, obs)
        end = now_ms()
        robot = control.robot
        telemetry = dict(type="frame", session=self.session, stream=self.stream, side=self.side,
                         source=self.source, frame=frame, decoded_ms=decoded_ms,
                         observation=obs, calibration=control.calibration, neutral=control.neutral,
                         target=control.target, robot=robot, state=robot["state"],
                         stable=control.stable() and (robot["state"] != "HOLD" or
                                                       control.frame > control.last_applied_frame),
                         seq=control.seq, rejected=rejected, resume_required=control.resume_required,
                         settings=dict(depth="approximate", side=self.side, source=self.source,
                                       gain=control.mapper.gain, max_age_ms=MAX_AGE,
                                       invert=control.mapper.invert.copy()),
                         timing=dict(pose_ms=pose_ms, queue_ms=start-decoded_ms,
                                     camera_ms=max(0,pose_end-start-pose_ms), sim_ms=end-pose_end,
                                     render_ms=robot.get("render_ms"),
                                     age_ms=end-decoded_ms, measured_ms=robot["measured_ms"]),
                         stats=stats, recording=self.recorder.status())
        # Save state transitions for the same snapshot, before writing the joined sample.
        if self.last_state != (robot["state"], robot["reason"]):
            self.last_state = (robot["state"], robot["reason"])
            await self.recorder.event(dict(type="state", state=robot["state"], reason=robot["reason"]))
        await self.recorder.sample(telemetry, camera, image)
        await self.emit(**telemetry)
        if self.preview:
            await self.preview.publish(frame, camera, image)

    async def camera_lost(self, reason="camera_lost"):
        if self.closing or self.lost:
            return
        self.lost = True
        try:
            await self.control.action("hold", reason)
            if reason == "camera_start_timeout":
                await self.emit(type="error", reason="No video arrived. Check camera access and try again.")
            elif reason == "preview_timeout":
                await self.emit(type="error", reason="Preview stalled. Reconnect for fresh frames.")
            else:
                await self.emit(type="state", state=self.control.robot["state"], reason=reason)
        finally:
            await self.close(4408)

    async def disconnect(self, code):
        await self.release()

    async def close_simulator(self):
        async with self.control.lock:
            self.control.failed = True
            await asyncio.to_thread(self.sim.close)

    async def release(self):
        global active
        if active is not self or self.closing:
            return
        self.closing = True
        if self.monitor:
            # Let an in-flight simulator exchange drain before closing the pipe.
            await asyncio.gather(self.monitor, return_exceptions=True)
        cleanup = []
        if self.camera:
            cleanup.append(self.camera.shutdown())
        if self.preview:
            cleanup.append(self.preview.close())
        if self.sim:
            cleanup.append(self.close_simulator())
        if self.worker:
            cleanup.append(asyncio.get_running_loop().run_in_executor(self.pool, self.worker.vision.close))
        try:
            for result in await asyncio.gather(*cleanup, return_exceptions=True):
                if isinstance(result, BaseException):
                    log.error("Shutdown failed: %s", result)
        finally:
            self.pool.shutdown(wait=False)
            active = None
            if self.recorder:
                await self.recorder.close()
