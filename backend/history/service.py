"""A single ordered writer per session. Producers never wait for disk on frames."""
import asyncio
import logging
from concurrent.futures import Future
from hashlib import sha256
from queue import Full, Queue
from threading import Thread

from django.conf import settings
from django.db import connections
from django.utils import timezone

from contracts import now_ms
from .archive import Archive, LIMIT
from .models import Event, Recording, Session, WRITER

log = logging.getLogger(__name__)


def session_metadata(telemetry):
    # Session summaries contain only calibration parameters, even if a caller
    # keeps an entire reference observation around for live inspection.
    neutral = telemetry.get("neutral", telemetry.get("calibration"))
    if isinstance(neutral, dict):
        fields = ("frame", "xyz_m", "quat_xyzw", "center", "span_px", "palm", "scale")
        neutral = {key: neutral[key] for key in fields if key in neutral}
        if "calibration" in telemetry:
            neutral["id"] = telemetry["calibration"]
    return neutral, telemetry.get("settings")


def owner_id(key):
    # A session index must not double as a reusable browser credential.
    return sha256(key.encode()).hexdigest()


async def open_session(session: str, owner: str, side: str, source: str):
    if not owner:
        raise ValueError("missing owner")
    row = await Session.objects.acreate(id=session, owner=owner_id(owner), side=side, source=source,
                                        settings={"side": side, "source": source})
    return Recorder(row)


class Recorder:
    def __init__(self, session):
        self.session = session
        self.epoch = now_ms()
        self.take = None
        self.archive = None
        self.closed = False
        self.dropped = 0
        self.messages = Queue(maxsize=32)
        self.report = dict(id=None, state="idle", recording=False, frames=0, size_bytes=0,
                           reason="", limit_bytes=getattr(settings, "RECORDING_LIMIT_BYTES", LIMIT))
        self.thread = Thread(target=self._run, daemon=True, name="recorder")
        self.thread.start()

    def status(self):
        return {**self.report, "dropped": self.dropped}

    async def _command(self, action):
        if self.closed:
            return False
        if action == "close":
            self.closed = True
        result = Future()
        # Reserve queue slots for finish/close even if frames arrive faster than disk.
        await asyncio.to_thread(self.messages.put, (action, (), result))
        return await asyncio.shield(asyncio.wrap_future(result))

    async def start(self):
        return await self._command("start")

    async def finish(self):
        return await self._command("finish")

    async def close(self):
        await self._command("close")
        await asyncio.to_thread(self.thread.join)

    async def event(self, payload):
        if not self.closed:
            self._submit("event", now_ms() - self.epoch, payload.copy())

    async def sample(self, telemetry, camera_jpeg, robot_jpeg):
        if self.closed:
            return
        if self.report["recording"]:
            self._submit("sample", telemetry.copy(), camera_jpeg, robot_jpeg)
        else:
            calibration, params = session_metadata(telemetry)
            if calibration != self.session.calibration or (params and params != self.session.settings):
                self._submit("metadata", calibration, params)

    def _submit(self, action, *args):
        if action == "sample" and self.messages.qsize() >= 24:
            self.dropped += 1
            return
        try:
            self.messages.put_nowait((action, args, None))
        except Full:
            self.dropped += 1

    def _run(self):
        try:
            while True:
                action, args, result = self.messages.get()
                try:
                    ok = self._dispatch(action, *args)
                except Exception as exc:
                    ok = False
                    reason = str(exc) if str(exc) in {"recording_limit", "low_disk_space",
                                                     "missing_image", "out_of_order",
                                                     "session_mismatch"} else "write_failed"
                    log.exception("Session writer failed on %s", action)
                    self.report.update(recording=False, state="incomplete", reason=reason)
                    if self.take:
                        try:
                            self._end(reason)
                        except Exception:
                            log.exception("Could not finalize incomplete recording")
                if result is not None:
                    result.set_result(ok)
                if action == "close":
                    return
        finally:
            connections.close_all()

    def _dispatch(self, action, *args):
        if action == "start":
            if self.take:
                return False
            self.dropped = 0
            self.take = Recording.objects.create(session=self.session, writer=WRITER)
            self.report.update(id=str(self.take.pk), frames=0, size_bytes=0, reason="")
            self.archive = Archive(settings.RECORDING_ROOT, self.take.id, self.session.id,
                                   self.report["limit_bytes"])
            self.report.update(recording=True, state="recording")
        elif action == "finish":
            return self._end("")
        elif action == "close":
            self._end("disconnected")
            self.session.closed_at = timezone.now()
            self.session.save(update_fields=["closed_at"])
        elif action == "event":
            at_ms, payload = args
            Event.objects.create(session=self.session, at_ms=at_ms, payload=payload)
            if self.archive:
                self.archive.event(at_ms, payload)
        elif action == "metadata":
            self._metadata(*args)
        elif action == "sample" and self.archive:
            self.archive.append(*args)
            self._metadata(*session_metadata(args[0]))
            self.report.update(frames=len(self.archive.index), size_bytes=self.archive.size)
            if len(self.archive.index) == 1 or len(self.archive.index) % 16 == 0:
                self._checkpoint()
        return True

    def _metadata(self, calibration, params):
        params = params or self.session.settings
        if calibration != self.session.calibration or params != self.session.settings:
            self.session.calibration = calibration
            self.session.settings = params
            self.session.save(update_fields=["calibration", "settings"])

    def _checkpoint(self):
        self.take.dropped = self.dropped
        if self.archive:
            self.archive.manifest(self.take.state, self.take.reason, self.dropped)
            self.take.index = self.archive.index
            self.take.size_bytes = self.archive.size
        self.take.save()

    def _end(self, reason):
        if not self.take:
            return False
        if not reason and not self.archive.index:
            reason = "no_frames"
        self.take.state = "incomplete" if reason else "complete"
        self.take.reason = reason
        self.take.ended_at = timezone.now()
        self.report.update(recording=False, state=self.take.state, reason=reason)
        try:
            try:
                self._checkpoint()
            except OSError:
                # A full or disconnected volume can prevent manifest replacement.
                # Preserve PostgreSQL's last flushed index and close the take.
                self.take.state = "incomplete"
                self.take.reason = reason or "write_failed"
                self.take.save(update_fields=["state", "reason", "ended_at", "dropped"])
                raise
        finally:
            if self.archive:
                self.archive.files.close()
            self.archive = self.take = None
        return not reason
