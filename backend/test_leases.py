"""Exercise real operator, mapper and interlock without devices or a running stack."""
import asyncio
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import station
from contracts import MAX_AGE, now_ms
from motion import match
from test_contracts import hand, sample
from test_station import Fixture


class SimulatorPipe(Fixture):
    """In-process simulator endpoint using the same independent interlock."""

    def __init__(self, session, stream):
        super().__init__()
        self.gate.session = session
        self.gate.stream = stream
        self.process = self
        self.closes = 0

    def response(self, timeout):
        return sample()["target"], b"jpeg"

    def request(self, command):
        state, jpeg = super().request(command)
        return state | {"applied_seq": self.gate.seq}, jpeg

    def is_alive(self):
        return self.closes == 0

    def close(self):
        self.closes += 1
        self.hold()


class LeaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sent = asyncio.Queue()
        self.op = station.Operator()
        self.op.base_send = self.sent.put
        self.op.scope = {
            "session": SimpleNamespace(session_key="operator", get={"operator": True}.get),
            "query_string": b"side=Right&source=webcam",
        }
        self.worker = Mock()
        self.worker.process.return_value = (hand(), b"camera", 12)
        self.recorder = SimpleNamespace(event=AsyncMock(), sample=AsyncMock(), close=AsyncMock(),
                                        status=lambda: {})
        with (patch("station.Simulator", SimulatorPipe),
              patch("station.Worker", return_value=self.worker),
              patch("station.open_session", return_value=self.recorder)):
            await self.op.connect()
        self.addAsyncCleanup(self.op.release)
        self.assertEqual((await self.sent.get())["type"], "websocket.accept")
        self.ready = await self.message()
        self.assertEqual(self.ready["type"], "ready")
        self.control = self.op.control
        self.sim = self.op.sim
        self.assertEqual(self.sim.gate.state, "HOLD")
        self.assertIs(station.active, self.op)

    async def message(self):
        signal = await asyncio.wait_for(self.sent.get(), timeout=2)
        return json.loads(signal["text"])

    async def prepare(self):
        self.op.camera = SimpleNamespace(shutdown=AsyncMock())
        self.assertIs(station.claim_camera(self.ready["camera"], self.op.owner), self.op)
        for frame in range(1, 4):
            await self.control.update(frame, now_ms(), hand())

    async def attach_preview(self):
        preview = station.Preview()
        preview.scope = self.op.scope
        output = asyncio.Queue()
        preview.base_send = output.put
        await preview.connect()
        await preview.receive(json.dumps({"token": self.ready["preview"]}))
        self.assertIs(self.op.preview, preview)
        await preview.publish(3, b"input", b"output")
        await preview.receive('{"frame":3}')
        return preview

    async def arm(self):
        await self.prepare()
        await self.attach_preview()
        await self.op.receive(json.dumps({"seq": 1, "action": "follow"}))
        ack = await self.message()
        self.assertTrue(ack["ok"], ack)
        self.assertEqual(ack["frame"], 3)
        self.assertEqual(ack["applied_seq"], self.sim.gate.seq)
        self.assertEqual(ack["state"], self.sim.gate.state)
        self.assertEqual(self.sim.gate.state, "ARMED")
        self.assertIsNotNone(self.sim.goal)

    def held(self, reason):
        self.assertEqual(self.sim.gate.state, "HOLD")
        self.assertEqual(self.sim.gate.reason, reason)
        self.assertIsNone(self.sim.goal)

    async def test_direction_retry_does_not_pause_or_extend_arm(self):
        await self.arm()
        original = self.sim.gate.seq, self.sim.gate.deadline
        initial = dict.fromkeys("xyz", False)
        for seq, flags, accepted in [(1, initial | {"x": True}, False),
                                     (2, initial | {"z": 1}, False),
                                     (2, initial, True)]:
            await self.op.receive(json.dumps(dict(seq=seq, action="directions", invert=flags)))
            ack = await self.message()
            self.assertEqual(ack["ok"], accepted, ack)
            self.assertEqual(self.control.mapper.invert, initial)
            self.assertEqual(self.sim.gate.state, "ARMED")
            self.assertEqual((self.sim.gate.seq, self.sim.gate.deadline), original)
        self.sim.gate.tick(self.sim.gate.deadline + 1)
        self.held("expired")

    async def test_direction_ack_and_recorded_frame_survive_loss_and_later_edits(self):
        await self.arm()
        flags = dict(x=True, y=False, z=True)
        await self.op.receive(json.dumps(dict(seq=2, action="directions", invert=flags)))
        edited = await self.message()
        saved_event = self.recorder.event.await_args.args[0]
        self.assertTrue(edited["ok"], edited)
        self.assertTrue(edited["resume_required"])
        self.assertEqual(edited["state"], "HOLD")
        self.assertEqual(edited["applied_seq"], self.sim.gate.seq)
        self.held("directions_changed")
        await self.op.process(4, now_ms(), None, {})
        self.assertEqual((await self.message())["settings"]["invert"], flags)
        held = self.recorder.sample.await_args.args[0]
        # One observation RPC follows the acknowledged hold.
        self.assertEqual(held["seq"], edited["applied_seq"] + 1)
        self.assertTrue(held["resume_required"])
        self.assertIsNone(held["target"])

        await self.control.update(5, now_ms(), hand() | {"tracked": False})
        for frame in range(6, 10):
            await self.control.update(frame, now_ms(), hand())
        self.assertTrue(self.control.stable())
        self.held("tracking_lost")
        for seq, action in enumerate(("follow", "arm", "neutral"), start=3):
            await self.op.receive(json.dumps(dict(seq=seq, action=action)))
            self.assertEqual((await self.message())["reason"], "resume_required")
        self.assertIsNone(self.sim.goal)
        await self.op.receive('{"action":"resume","seq":6}')
        resumed = await self.message()
        self.assertTrue(resumed["ok"], resumed)
        self.assertEqual(resumed["state"], "ARMED")
        self.assertFalse(resumed["resume_required"])

        await self.op.receive(json.dumps(dict(seq=7, action="directions",
                                              invert=dict.fromkeys("xyz", False))))
        self.assertTrue((await self.message())["ok"])
        self.assertEqual(edited["invert"], flags)
        self.assertEqual(held["settings"]["invert"], flags)
        self.assertEqual(saved_event["invert"], flags)
        await self.op.camera_lost()
        await self.op.receive('{"action":"resume","seq":8}')
        self.held("camera_lost")

    async def test_initialization_token_is_scoped_and_single_use(self):
        camera = self.ready["camera"]
        self.assertIsNone(station.claim_camera(camera, "another_session"))
        self.assertIsNone(station.claim_camera(self.ready["preview"], self.op.owner))
        self.assertIs(station.claim_camera(camera, self.op.owner), self.op)
        self.assertIsNone(station.claim_camera(camera, self.op.owner))
        self.assertFalse(self.control.stable())
        self.assertEqual(self.control.calibration, 0)

    async def test_no_motion_on_missing_or_stalled_preview(self):
        await self.prepare()
        await self.op.receive('{"action":"follow","seq":1}')
        self.assertEqual((await self.message())["reason"], "preview_unavailable")
        self.assertEqual(self.sim.gate.state, "HOLD")
        preview = await self.attach_preview()
        await preview.publish(4, b"input", b"output")
        preview.sent_ms -= 1600
        await self.op.receive('{"action":"follow","seq":2}')
        self.assertEqual((await self.message())["reason"], "preview_unavailable")
        self.assertEqual(self.sim.gate.state, "HOLD")
        self.assertEqual(self.sim.gate.calibration, 0)

    async def test_expired_operator_cannot_calibrate_and_arm(self):
        await self.prepare()
        await self.attach_preview()
        self.control.last_tick -= 1600
        await self.op.receive('{"action":"follow","seq":1}')
        ack = await self.message()
        self.assertFalse(ack["ok"])
        self.assertTrue(ack["reason"])
        self.assertEqual(self.sim.gate.state, "HOLD")
        self.assertEqual(self.sim.gate.calibration, 0)

    async def test_late_frame_clears_goal_before_first_rearm(self):
        await self.arm()
        self.control.decoded_ms -= MAX_AGE + 10
        await self.control.update(4, now_ms() - MAX_AGE - 1, hand())
        self.held("expired")
        await self.control.update(5, now_ms(), hand())
        await self.op.receive('{"action":"arm","seq":2}')
        ack = await self.message()
        # The independent monitor can announce the hold before the action reply.
        if ack["type"] == "state":
            self.assertEqual(ack["state"], "HOLD")
            ack = await self.message()
        self.assertEqual(ack["type"], "ack")
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["reason"], "stable_tracking_required")
        self.assertIsNone(self.sim.goal)

    async def test_expired_heartbeat_disarms_and_tick_does_not_resume(self):
        await self.arm()
        self.control.last_tick -= 1600
        state = await self.message()
        self.held("operator_timeout")
        self.assertEqual(state["reason"], self.sim.gate.reason)
        await self.op.receive('{"type":"tick"}')
        self.assertEqual((await self.message())["type"], "pong")
        self.held("operator_timeout")

    async def test_no_decoded_frames_during_motion(self):
        await self.arm()
        self.control.decoded_ms -= MAX_AGE + 1
        state = await self.message()
        self.held("camera_timeout")
        self.assertEqual(state["reason"], self.sim.gate.reason)

    async def test_camera_loss_latched_against_late_frames_and_actions(self):
        await self.arm()
        await asyncio.gather(self.op.camera_lost(), self.op.camera_lost())
        self.held("camera_lost")
        self.assertEqual((await self.message())["reason"], self.sim.gate.reason)
        self.assertEqual((await asyncio.wait_for(self.sent.get(), 2))["code"], 4408)
        before = self.sim.gate.seq
        await self.op.process(4, now_ms(), None, {})
        await self.op.receive('{"action":"reset","seq":2}')
        self.assertEqual(self.sim.gate.seq, before)
        self.assertTrue(self.op.lost)
        self.recorder.sample.assert_not_awaited()

    async def test_preview_timeout_and_ack_backpressure(self):
        await self.arm()
        preview = self.op.preview
        await preview.publish(4, b"input", b"output")
        await preview.publish(5, b"input", b"output")
        self.assertEqual(preview.pending, 4)
        await preview.receive('{"frame":4}')
        self.assertIsNone(preview.pending)
        await preview.publish(6, b"input", b"output")
        preview.sent_ms -= 1600
        error = await self.message()
        await asyncio.wait_for(self.op.monitor, timeout=2)
        self.held("preview_timeout")
        self.assertIn("stalled", error["reason"])
        self.assertTrue(self.op.lost)
        self.assertEqual((await asyncio.wait_for(self.sent.get(), 2))["code"], 4408)
        await self.op.disconnect(4408)
        self.assertIsNone(station.active)

    async def test_ambiguous_then_reacquired_requires_explicit_resume(self):
        await self.arm()
        obs = hand()
        wrists = [[.50, .50], [.51, .50]]
        self.assertIsNone(match(obs["arm"], wrists, 9/16))
        obs.update(tracked=False, hands=2)
        await self.control.update(4, now_ms(), obs)
        self.held("tracking_lost")
        for frame in (5, 6):
            await self.control.update(frame, now_ms(), hand())
        self.assertEqual(await self.control.action("arm"), "stable_tracking_required")
        await self.control.update(7, now_ms(), hand())
        self.held("tracking_lost")
        self.assertFalse(await self.control.action("arm"))
        self.assertEqual(self.sim.gate.state, "ARMED")

    async def test_other_stream_never_extends_the_gate_deadline(self):
        await self.arm()
        deadline = self.sim.gate.deadline
        cmd = sample() | {"session": self.op.session, "stream": "old", "decoded_ms": deadline - 1,
                          "seq": self.control.seq + 1, "frame": 10}
        self.assertEqual(self.sim.gate.accept(cmd, deadline - 1), "wrong_owner")
        self.assertEqual(self.sim.gate.deadline, deadline)
        self.sim.gate.tick(deadline + 1)
        self.held("expired")

    async def test_cancelled_frame_drains_simulator_before_parallel_shutdown(self):
        await self.arm()
        entered, resume = threading.Event(), threading.Event()
        request = self.sim.request

        def delayed(command):
            entered.set()
            if not resume.wait(timeout=3):
                raise TimeoutError("test RPC stalled")
            return request(command)

        self.sim.request = delayed
        frame = asyncio.create_task(self.control.update(4, now_ms(), hand()))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            frame.cancel()
            await asyncio.sleep(0)
            self.assertTrue(self.control.lock.locked())
            teardown = asyncio.gather(self.op.disconnect(1000), self.op.release())
        finally:
            resume.set()
        with self.assertRaises(asyncio.CancelledError):
            await frame
        await asyncio.wait_for(teardown, timeout=3)
        self.assertIsNone(station.active)
        self.assertEqual(self.sim.closes, 1)
        self.op.camera.shutdown.assert_awaited_once()
        self.worker.vision.close.assert_called_once()
        self.recorder.close.assert_awaited_once()
        self.assertIsNone(self.sim.goal)
