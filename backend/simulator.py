"""Independent clock, fixed-step physics and bounded request/reply adapter."""
from multiprocessing import get_context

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
        elif action in ("arm", "target"):
            if action == "target" and self.state != "ARMED":
                return "arm_required"
            if action == "arm" and (self.needs_neutral or self.state != "HOLD"):
                return "neutral_required"
            reason = rejection(cmd, self.session, self.stream, self.calibration,
                               previous_seq, self.frame, now)
            if cmd["decoded_ms"] < self.last_decoded:
                reason = "expired"
            if reason:
                self.hold(reason)
                return reason
            self.robot.apply(cmd["target"])
            self.last_decoded = cmd["decoded_ms"]
            self.frame = cmd["frame"]
            self.deadline = cmd["decoded_ms"] + MAX_AGE
            self.state, self.reason = "ARMED", ""
        else:
            self.hold("invalid_action")
            return "invalid_action"
        return ""


def run(pipe, session, stream):
    from robot import Robot

    robot = Robot()
    gate = Interlock(robot, session, stream)
    previous = now_ms()
    try:
        pipe.send((robot.state(), robot.render()))
        while True:
            pending = pipe.poll(.005)
            now = now_ms()
            gate.tick(now)
            robot.step(max(0, min(25, now - previous)) / 1000)
            previous = max(now, previous)
            if not pending:
                continue
            command = pipe.recv()
            if command is None:
                break
            rejected = ""
            if command["action"] != "observe":
                rejected = gate.accept(command, now_ms())
            # Sample feedback after the first bounded actuator step.
            if gate.state == "ARMED":
                robot.step(.005)
                previous = now_ms() + 5
            state = robot.state()
            state.update(state=gate.state, reason=gate.reason, rejected=rejected,
                         applied_seq=gate.seq, measured_ms=now_ms())
            pipe.send((state, robot.render() if command.get("render") else None))
    except (EOFError, BrokenPipeError):
        pass
    finally:
        robot.hold()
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
