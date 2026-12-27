"""Independent clock, fixed-step physics and bounded request/reply adapter."""
from multiprocessing import get_context
from queue import Empty, Queue
from threading import Event, Thread

from contracts import MAX_AGE, now_ms, rejection


class Interlock:
    def __init__(self, robot, session, stream):
        self.robot = robot
        self.session = session
        self.stream = stream
        self.calibration = self.seq = self.frame = self.deadline = 0
        self.needs_neutral = True
        self.last_decoded = 0
        self.state = "HOLD"
        self.reason = "neutral_required"

    def hold(self, reason):
        self.robot.hold()
        if self.state != "STOPPED":
            self.state = "HOLD"
            self.reason = reason

    def tick(self, now):
        if self.state == "ARMED" and now > self.deadline:
            self.hold("expired")

    def accept(self, cmd, now):
        self.tick(now)
        if (cmd["session"], cmd["stream"]) != (self.session, self.stream):
            return "wrong_owner"
        if any(type(cmd.get(key)) is not int for key in ("seq", "frame", "decoded_ms", "calibration")):
            self.hold("invalid_sequence")
            return "invalid_sequence"
        if cmd["seq"] <= self.seq:
            self.hold("duplicate")
            return "duplicate"
        previous_seq, self.seq = self.seq, cmd["seq"]
        action = cmd["action"]
        if action == "stop":
            self.hold("stopped")
            self.state = "STOPPED"
        elif action == "reset":
            self.state = "HOLD"
            self.needs_neutral = True
            self.hold("neutral_required")
        elif self.state == "STOPPED":
            return "stopped"
        elif action == "hold":
            self.hold(cmd["reason"])
        elif action == "neutral" and cmd["calibration"] == self.calibration + 1:
            self.hold("ready")
            self.calibration += 1
            self.needs_neutral = False
        elif action in ("arm", "resume", "target"):
            if action == "target" and self.state != "ARMED":
                return "arm_required"
            if action in ("arm", "resume") and (self.needs_neutral or self.state != "HOLD"):
                return "neutral_required"
            reason = rejection(cmd, self.session, self.stream, self.calibration,
                               previous_seq, self.frame, now)
            if cmd["decoded_ms"] < self.last_decoded:
                reason = "expired"
            if reason:
                self.hold(reason)
                return reason
            if action == "resume":
                # Re-latch on the physics thread after all freshness checks.
                # A held arm can settle between RPCs. Never solve the old pose.
                self.robot.hold()
            else:
                self.robot.apply(cmd["target"])
            self.last_decoded = cmd["decoded_ms"]
            self.frame = cmd["frame"]
            self.deadline = cmd["decoded_ms"] + MAX_AGE
            self.state, self.reason = "ARMED", ""
        else:
            self.hold("invalid_action")
            return "invalid_action"
        return ""


class Physics:
    """One writer for the actuator state. One detached response per request."""
    def __init__(self, robot, session, stream):
        self.robot = robot
        self.gate = Interlock(robot, session, stream)
        # The parent issues one synchronous RPC at a time. Never build a queue
        # of old movements or block the watchdog on the JPEG/pipe consumer.
        self.commands = Queue(maxsize=1)
        self.samples = Queue(maxsize=1)
        self.finished = Event()
        self.clock = Thread(target=self.run, name="so101-physics", daemon=True)

    def run(self):
        previous = now_ms()
        try:
            while not self.finished.is_set():
                try:
                    command = self.commands.get(timeout=.005)
                except Empty:
                    command = None
                now = now_ms()
                self.gate.tick(now)
                self.robot.step(max(0, min(25, now - previous)) / 1000)
                previous = max(previous, now)
                if command is None:
                    continue
                rejected = ""
                if command["action"] != "observe":
                    rejected = self.gate.accept(command, now_ms())
                self.gate.tick(now_ms())
                if self.gate.state == "ARMED" and previous <= now:
                    # Feedback includes one bounded actuator step, accounted for
                    # against the next elapsed interval.
                    self.robot.step(.005)
                    previous += 5
                state = self.robot.state()
                state.update(state=self.gate.state, reason=self.gate.reason, rejected=rejected,
                             applied_seq=self.gate.seq, measured_ms=now_ms())
                self.samples.put_nowait((state, self.robot.request.copy()))
        finally:
            self.robot.hold()

    def sample(self, command):
        self.commands.put_nowait(command)
        return self.samples.get(timeout=1)


def run(pipe, session, stream):
    from robot import Robot

    robot = Robot()
    physics = Physics(robot, session, stream)
    try:
        # The child main thread owns the GL context throughout its lifetime.
        initial = robot.state()
        pipe.send((initial, robot.render(initial, robot.request.copy())))
        physics.clock.start()
        while True:
            command = pipe.recv()
            if command is None:
                break
            state, request = physics.sample(command)
            image = None
            if command.get("render"):
                start = now_ms()
                image = robot.render(state, request)
                state["render_ms"] = now_ms() - start
            pipe.send((state, image))
    except (EOFError, BrokenPipeError, ConnectionResetError):
        pass
    finally:
        physics.finished.set()
        if physics.clock.is_alive():
            physics.clock.join()
        robot.close()
        pipe.close()


class Simulator:
    """The parent makes one RPC at a time, with no motion queue."""
    def __init__(self, session, stream):
        context = get_context("spawn")
        self.pipe, child = context.Pipe()
        self.process = context.Process(target=run, args=(child, session, stream), daemon=True)
        self.process.start()
        child.close()

    def response(self, timeout=2):
        if not self.pipe.poll(timeout):
            raise TimeoutError("simulator stalled")
        return self.pipe.recv()

    def request(self, command):
        self.pipe.send(command)
        return self.response()

    def close(self):
        self.pipe.close()
        self.process.join(1)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join()
