"""Only the controller constructs targets. The browser supplies actions, never poses."""
import asyncio

from contracts import MAX_AGE, now_ms, valid_target


class Controller:
    def __init__(self, session, stream, simulator, mapper):
        self.session = session
        self.stream = stream
        self.sim = simulator
        self.mapper = mapper
        self.lock = asyncio.Lock()
        self.seq = self.calibration = self.streak = self.frame = self.decoded_ms = 0
        self.neutral = self.observation = self.target = None
        self.robot = dict(state="HOLD", reason="initializing")
        self.last_tick = now_ms()
        self.failed = False
        self.last_applied_frame = 0
        self.resume_required = False

    def stable(self):
        now = now_ms()
        return (self.streak >= 3 and 0 <= now - self.decoded_ms <= MAX_AGE
                and now - self.last_tick <= 1500)

    async def rpc(self, action, reason="", render=False):
        if self.failed:
            raise ConnectionError("Simulator offline")
        self.seq += 1
        command = dict(session=self.session, stream=self.stream, action=action, reason=reason,
                       calibration=self.calibration, seq=self.seq, frame=self.frame,
                       decoded_ms=self.decoded_ms, target=self.target, render=render)
        try:
            exchange = asyncio.create_task(asyncio.to_thread(self.sim.request, command))
            try:
                self.robot, image = await asyncio.shield(exchange)
            except asyncio.CancelledError:
                # Cancellation cannot interrupt the blocking pipe reader.
                await asyncio.gather(exchange, return_exceptions=True)
                raise
            if self.robot["state"] == "ARMED" and action in ("arm", "target"):
                self.last_applied_frame = self.frame
        except BaseException:
            self.failed = True
            raise
        return self.robot["rejected"], image

    async def update(self, frame, decoded_ms, observation):
        async with self.lock:
            self.target = None
            if frame <= self.frame or decoded_ms < self.decoded_ms:
                self.streak = 0
                return await self.rpc("hold", "duplicate", True)
            if decoded_ms - self.decoded_ms > MAX_AGE:
                self.streak = 0
            self.frame, self.decoded_ms = frame, decoded_ms
            self.observation = observation
            lost = ""
            if not 0 <= now_ms() - decoded_ms <= MAX_AGE:
                lost = "expired"
            elif not observation["tracked"]:
                lost = "tracking_lost"
            elif now_ms() - self.last_tick > 1500:
                lost = "operator_timeout"
            if lost:
                self.streak = 0
                return await self.rpc("hold", lost, True)
            if observation.get("association", "wrist") == "wrist":
                self.streak += 1
            else:
                self.streak = 0
            if self.neutral:
                try:
                    self.target = self.mapper.map(observation)
                    if not valid_target(self.target):
                        raise ValueError
                except ValueError:
                    self.streak = 0
                    self.target = None
                    return await self.rpc("hold", "invalid_target", True)
            if self.robot["state"] == "ARMED":
                return await self.rpc("target", render=True)
            return await self.rpc("observe", render=True)

    async def directions(self, invert):
        """Serialize validated direction changes with tracking and arm commands."""
        async with self.lock:
            if invert == self.mapper.invert:
                return ""
            self.target = None
            if self.robot["state"] != "STOPPED":
                error, _ = await self.rpc("hold", "directions_changed")
                if error:
                    return error
            # No pre-change reference or queued arm may drive the new axes.
            self.resume_required = self.resume_required or self.neutral is not None
            self.neutral = None
            self.streak = 0
            self.mapper.invert = invert.copy()
            return ""

    async def action(self, action, reason="operator"):
        async with self.lock:
            if action == "reset" and self.robot["state"] != "STOPPED":
                return "stop_required"
            if action == "resume":
                if not self.resume_required:
                    return "resume_not_required"
                action = "follow"
            elif self.resume_required and action in ("follow", "neutral", "arm"):
                return "resume_required"
            if action in ("neutral", "arm", "follow"):
                if self.robot["state"] != "HOLD":
                    return "hold_required"
                if self.frame <= self.last_applied_frame or not self.stable():
                    return "stable_tracking_required"
                if action in ("neutral", "follow"):
                    self.mapper.calibrate(self.observation, self.robot["xyz_m"], self.robot["quat_xyzw"])
                    self.calibration += 1
                    self.neutral = dict(frame=self.frame, xyz_m=self.robot["xyz_m"],
                                        quat_xyzw=self.robot["quat_xyzw"],
                                        center=self.mapper.center.tolist(), span_px=float(self.mapper.length),
                                        palm=self.mapper.neutral.tolist())
                    self.target = self.mapper.map(self.observation)
                    if self.resume_required:
                        # Hold latches measured joints. Start the jaw there too,
                        # even if the operator changed pinch during the pause.
                        measured = self.robot.get("joints_rad")
                        jaw = measured[5] if measured is not None else self.robot["gripper_rad"]
                        jaw = max(0., min(1.5, jaw))
                        self.mapper.opening = jaw
                        self.target.update(xyz_m=self.robot["xyz_m"], quat_xyzw=self.robot["quat_xyzw"],
                                           gripper_rad=jaw)
                    if action == "follow":
                        error, _ = await self.rpc("neutral", reason)
                        if error:
                            return error
                        action = "arm"
                elif not self.neutral:
                    return "neutral_required"
            if action in ("stop", "reset"):
                self.neutral = self.target = None
                self.resume_required = False
                self.streak = 0
            error, _ = await self.rpc(action, reason)
            if not error and action == "arm":
                self.resume_required = False
            return error
