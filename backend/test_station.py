import asyncio
import unittest
from unittest.mock import patch

from asgiref.sync import async_to_sync
from channels.testing import WebsocketCommunicator
from django.test import TransactionTestCase

from asgi import application
from contracts import MAX_AGE, now_ms
from control import Controller
from motion import Mapper
from simulator import Interlock
from test_contracts import hand, sample


class Fixture:
    def __init__(self):
        self.gate = Interlock(self, "demo", "cam")

    def hold(self):
        self.goal = None

    def apply(self, goal):
        self.goal = goal

    def request(self, command):
        now = now_ms()
        self.gate.tick(now)
        error = "" if command["action"] == "observe" else self.gate.accept(command, now)
        state = sample()["target"] | dict(state=self.gate.state, reason=self.gate.reason,
                                          rejected=error, measured_ms=now)
        return state, b"jpeg"


class OperatorTests(unittest.IsolatedAsyncioTestCase):
    async def test_future_decode_and_expired_operator(self):
        control = Controller("demo", "cam", Fixture(), Mapper())
        await control.update(1, now_ms()+1500, hand())
        self.assertEqual(control.robot["reason"], "expired")
        self.assertFalse(control.stable())
        other = Controller("demo", "cam", Fixture(), Mapper())
        for frame in range(1, 4):
            await other.update(frame, now_ms(), hand())
        other.last_tick = now_ms() - 1600
        self.assertFalse(other.stable())
        self.assertEqual(await other.action("neutral"), "stable_tracking_required")

    async def test_start_and_resume_at_measured_pose(self):
        c = Controller("demo", "cam", Fixture(), Mapper())
        self.assertEqual(await c.action("follow"), "stable_tracking_required")
        for n in range(1, 4):
            await c.update(n, now_ms(), hand())
        self.assertFalse(await c.action("follow"))
        self.assertEqual(c.robot["state"], "ARMED")
        self.assertEqual(c.calibration, 1)
        await c.update(4, now_ms(), hand() | {"tracked": False})
        self.assertEqual(c.robot["state"], "HOLD")
        for n in range(5, 8):
            await c.update(n, now_ms(), hand() | {"association": "continuity"})
        self.assertEqual(await c.action("follow"), "stable_tracking_required")
        for n in range(8, 11):
            await c.update(n, now_ms(), hand())
        self.assertEqual(c.robot["state"], "HOLD")
        self.assertFalse(await c.action("follow"))
        self.assertEqual(c.calibration, 2)
        self.assertEqual(c.robot["state"], "ARMED")
        await c.action("stop")
        self.assertEqual(await c.action("follow"), "hold_required")

    async def test_reacquisition(self):
        fake = Fixture()
        control = Controller("demo", "cam", fake, Mapper())
        for n in range(1, 4):
            await control.update(n, now_ms(), hand())
        self.assertEqual(await control.action("arm"), "neutral_required")
        self.assertFalse(await control.action("neutral"))
        self.assertFalse(await control.action("arm"))
        await control.update(4, now_ms(), hand() | {"tracked": False})
        self.assertIsNone(fake.goal)
        self.assertEqual(await control.action("arm"), "stable_tracking_required")
        for n in range(5, 8):
            await control.update(n, now_ms(), hand())
        self.assertEqual(control.robot["state"], "HOLD")
        self.assertFalse(await control.action("arm"))
        control.last_tick -= 1700
        await control.update(8, now_ms(), hand())
        self.assertEqual(control.robot["reason"], "operator_timeout")

    async def test_stale_and_bad_updates(self):
        control = Controller("demo", "cam", Fixture(), Mapper())
        await control.update(3, now_ms() - MAX_AGE - 1, hand())
        self.assertEqual(control.robot["reason"], "expired")
        await control.update(3, now_ms(), hand())
        self.assertEqual(control.robot["reason"], "duplicate")


class AccessTests(TransactionTestCase):
    def socket(self, owner, origin=b"http://127.0.0.1:5173"):
        headers = [(b"origin", origin), (b"cookie", owner)]
        return WebsocketCommunicator(application, "/ws/control/?side=Right&source=webcam", headers=headers)

    def test_exclusive_and_reset(self):
        self.client.get("/api/health/")
        cookie = self.client.cookies.output(header="").strip().split(";")[0].encode()
        async_to_sync(self.exercise)(cookie)

    async def exercise(self, cookie):
        for owner, origin in [(b"", b"http://localhost:5173"), (cookie, b"https://example.org")]:
            refused = self.socket(owner, origin)
            self.assertFalse((await refused.connect())[0])
            await refused.disconnect()
        first = self.socket(cookie)
        self.assertTrue((await first.connect(timeout=8))[0])
        ready = await first.receive_json_from(timeout=40)
        self.assertEqual(ready["type"], "ready")
        try:
            other = self.socket(cookie)
            await other.connect()
            self.assertEqual((await other.receive_json_from())["type"], "busy")
            await other.disconnect()
            for seq, action, ok in [(1, "stop", True), (1, "reset", False), (2, "arm", False),
                                    (3, "reset", True), (4, "arm", False)]:
                await first.send_json_to(dict(action=action, seq=seq))
                ack = await first.receive_json_from()
                self.assertEqual(ack["ok"], ok, ack)
            flags = dict(x=True, y=False, z=True)
            for invalid in (None, [], {}, {"x": True}, flags | {"w": False},
                            flags | {"z": 1}, flags | {"y": "false"}, flags | {"x": None}):
                await first.send_json_to(dict(action="directions", seq=5, invert=invalid))
                self.assertFalse((await first.receive_json_from())["ok"])
            for malformed in (dict(action="directions", seq=5), dict(action="arm", seq=5, invert=flags),
                              dict(action="directions", seq=4, invert=flags)):
                await first.send_json_to(malformed)
                self.assertFalse((await first.receive_json_from())["ok"])
            await first.send_json_to(dict(action="directions", seq=5, invert=flags))
            ack = await first.receive_json_from()
            self.assertTrue(ack["ok"], ack)
            self.assertEqual(ack["invert"], flags)
            self.assertEqual(ack["state"], "HOLD")
            self.assertFalse(ack["resume_required"])
            await first.send_json_to(dict(action="directions", seq=5, invert=dict.fromkeys("xyz", False)))
            self.assertFalse((await first.receive_json_from())["ok"])
            await first.send_json_to(dict(action="resume", seq=6))
            self.assertEqual((await first.receive_json_from())["reason"], "preview_unavailable")
            await first.send_json_to(dict(action="stop", seq=7))
            ack = await first.receive_json_from()
            self.assertEqual(ack["invert"], flags)
            self.assertEqual(ack["state"], "STOPPED")
        finally:
            await first.disconnect(timeout=8)

    def test_dead_process_then_new_owner(self):
        self.client.get("/api/health/")
        cookie = self.client.cookies.output(header="").strip().split(";")[0].encode()
        async_to_sync(self.reconnect)(cookie)

    async def reconnect(self, cookie):
        import station
        first = self.socket(cookie)
        await first.connect(timeout=10)
        ready = await first.receive_json_from(timeout=40)
        failed_station = station.active
        failed_station.sim.process.terminate()
        failed_station.sim.process.join(3)
        self.assertEqual((await first.receive_json_from(timeout=4))["type"], "error")
        await first.disconnect(timeout=10)
        self.assertIsNone(station.active)
        other = self.socket(cookie)
        await other.connect(timeout=10)
        try:
            replacement = await other.receive_json_from(timeout=40)
            self.assertNotEqual(ready["session"], replacement["session"])
            self.assertIsNone(station.claim_camera(ready["camera"], station.active.owner))
            self.assertEqual(station.active.control.robot["state"], "HOLD")
        finally:
            await other.disconnect(timeout=10)

    def test_offline_teardown(self):
        self.client.get("/api/health/")
        cookie = self.client.cookies.output(header="").strip().split(";")[0].encode()
        with patch("station.Simulator", side_effect=RuntimeError("offline")):
            with self.assertLogs("station", level="ERROR"):
                async_to_sync(self.assert_released)(cookie)

    async def assert_released(self, cookie):
        import station
        socket = self.socket(cookie)
        await socket.connect()
        self.assertEqual((await socket.receive_json_from())["type"], "error")
        # Daphne can send 1000 or an application code in 3000–4999.
        self.assertEqual((await socket.receive_output())["code"], 4511)
        await socket.disconnect()
        self.assertIsNone(station.active)
