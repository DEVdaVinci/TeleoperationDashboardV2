"""Local stream contract. All deadlines use the host monotonic clock in ms."""
from math import isfinite
from time import monotonic_ns
from typing import NotRequired, TypedDict

MAX_AGE = 500
ACTIONS = ("follow", "neutral", "arm", "hold", "stop", "reset", "record", "finish", "directions", "resume")


def valid_invert(value):
    """Directions are an atomic replacement. Reject partial updates and numeric flags."""
    return (isinstance(value, dict) and value.keys() == {"x", "y", "z"}
            and all(type(flag) is bool for flag in value.values()))


def now_ms():
    return monotonic_ns() // 1_000_000


class Observation(TypedDict):
    tracked: bool
    arm: list[list[float]]
    uv: list[list[float]]
    world: list[list[float]]
    hands: int
    label: str | None
    # Optional fields on synthetic and pre-upgrade observations.
    association: NotRequired[str]
    tracking_reason: NotRequired[str]


class Target(TypedDict):
    xyz_m: list[float]
    quat_xyzw: list[float]
    gripper_rad: float


class Command(TypedDict):
    session: str
    stream: str
    frame: int
    seq: int
    calibration: int
    decoded_ms: int
    action: str
    target: Target | None


def valid_target(target):
    if not isinstance(target, dict):
        return False
    for key, size in (("xyz_m", 3), ("quat_xyzw", 4)):
        vector = target.get(key)
        if not isinstance(vector, list) or len(vector) != size:
            return False
        if any(type(x) not in (float, int) or abs(x) > 2 or not isfinite(x) for x in vector):
            return False
    grip = target.get("gripper_rad")
    return (type(grip) in (float, int) and 0 <= grip <= 1.5
            and abs(sum(x*x for x in target["quat_xyzw"]) - 1) < .001)


def rejection(cmd: Command, session: str, stream: str, calibration: int,
              last_seq: int, last_frame: int, now: int) -> str | None:
    if (cmd["session"], cmd["stream"]) != (session, stream):
        return "wrong_owner"
    if cmd["calibration"] != calibration:
        return "wrong_calibration"
    if cmd["seq"] <= last_seq or cmd["frame"] <= last_frame:
        return "duplicate"
    if not 0 <= now - cmd["decoded_ms"] <= MAX_AGE:
        return "expired"
    if not valid_target(cmd["target"]):
        return "invalid_target"
    return None
