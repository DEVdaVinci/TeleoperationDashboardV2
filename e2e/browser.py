"""Local Chrome acceptance. Default is Chromium's generated camera, never hardware."""
import argparse
import json
import math
import re
import subprocess
from urllib.parse import urlsplit
import statistics
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright


def describe(samples):
    if not samples:
        return {"n": 0}
    return {"n": len(samples), "median": round(statistics.median(samples), 2),
            "p95": round(sorted(samples)[-(-len(samples) * 95 // 100) - 1], 2)}


def verify_translations(frames):
    """Check direction in the raw image against the *requested* tool motion.

    Only compare adjacent frames of the same calibration. The output filter
    steps toward the workspace-clipped goal, so compare against the previous
    target, not the previous palm position or the IK-limited measured tool.
    """
    checked = {}
    for prior, row in zip(frames, frames[1:]):
        if row["state"] != "ARMED":
            continue
        neutral = row["neutral"]
        if prior["frame"] == neutral["frame"]:
            before = neutral["xyz_m"]
        elif prior["state"] == "ARMED" and prior["calibration"] == row["calibration"]:
            before = prior["target"]["xyz_m"]
        else:
            continue
        obs = row["observation"]
        uv = [(u * 960, v * 960 * obs.get("aspect", 9/16)) for u, v, _ in obs["uv"]]
        span = max(math.dist(uv[0], uv[j]) for j in (5, 9, 13, 17))
        # More span requests forward; raw image left requests robot-right (-Y).
        raw = (span - neutral["span_px"], uv[9][0] - neutral["center"][0],
               neutral["center"][1] - uv[9][1])
        flags = row["settings"]["invert"]
        key = "".join(axis for axis in "xyz" if flags[axis]) or "default"
        counts = checked.setdefault(key, [0, 0, 0])
        for i, axis in enumerate("xyz"):
            sign = -1 if flags[axis] else 1
            delta = raw[i] * (.0026, .00048, .00072)[i] * row["settings"]["gain"]
            goal = neutral["xyz_m"][i] + sign * delta
            goal = min((.41, .25, .41)[i], max((.08, -.25, .015)[i], goal))
            if abs(goal - before[i]) > .0001:
                step = row["target"]["xyz_m"][i] - before[i]
                assert step * (goal - before[i]) > 0, (row["side"], key, axis, row["frame"])
                counts[i] += 1
    print("Translation sign checks (X, Y, Z)", checked)
    for mask in ("default", "x", "y", "z", "xz"):
        assert mask in checked and all(checked[mask]), f"Insufficient clip movement for {mask}"


class Run:
    def __init__(self, page):
        self.page = page
        self.frames, self.acks, self.sent = [], [], {}
        self.previews = 0
        self.errors = []
        self.preview_numbers = set()
        page.set_default_timeout(25_000)
        page.on("websocket", self.listen)
        page.on("pageerror", lambda error: self.errors.append(str(error)))

    def listen(self, socket):
        if not urlsplit(socket.url).path.startswith("/ws/"):
            return
        def sent(payload):
            if isinstance(payload, str):
                message = json.loads(payload)
                if "seq" in message:
                    self.sent[message["seq"]] = time.perf_counter()

        def received(payload):
            if isinstance(payload, bytes):
                if "/preview/" in socket.url:
                    length = int.from_bytes(payload[:4], "big")
                    header = json.loads(payload[4:4 + length])
                    body = payload[4 + length:]
                    camera_bytes = header["camera_bytes"]
                    if (header["frame"] > 0 and body.startswith(b"\xff\xd8")
                            and body[camera_bytes:].startswith(b"\xff\xd8")):
                        self.previews += 1
                        self.preview_numbers.add(header["frame"])
                return
            message = json.loads(payload)
            if message.get("type") in ("ready", "error", "busy", "answer"):
                print(urlsplit(socket.url).path, message["type"], message.get("reason", message.get("message", "")))
            if message.get("type") == "stats" and not self.frames:
                print("Decoder", message.get("ice_state"), message.get("decoded_frames"))
            if message.get("type") == "frame":
                self.frames.append(message)
            if message.get("type") == "ack" and "seq" in message:
                started = self.sent.pop(message["seq"])
                elapsed_ms = (time.perf_counter() - started) * 1000
                self.acks.append((message, elapsed_ms))

        socket.on("framesent", sent)
        socket.on("framereceived", received)

    def wait(self, condition, what, timeout=25):
        deadline = time.monotonic() + timeout
        while not condition():
            offline = (what.startswith("live decode") and
                       self.page.get_by_role("button", name="Connect", exact=True).is_visible() and time.monotonic() > deadline - timeout + 2)
            if self.errors or offline or time.monotonic() > deadline:
                raise AssertionError(f"{what}: {len(self.frames)} frames, {self.previews} previews, "
                                     f"page errors {self.errors}, UI {self.page.locator('body').inner_text()[:700]}")
            self.page.wait_for_timeout(100)

    def click(self, label):
        self.page.get_by_role("button", name=label, exact=True).first.click()

    def command(self, label):
        previous = len(self.acks)
        self.click(label)
        self.wait(lambda: len(self.acks) > previous, f"acknowledgment for {label}")
        response, _ = self.acks[-1]
        assert response["ok"], (label, response.get("reason"))

    def state(self, name):
        expect(self.page.get_by_test_id("state")).to_have_text(name, timeout=8_000)

    def connect(self, side, clip):
        self.frames.clear()
        self.preview_numbers.clear()
        self.previews = 0
        self.click(side)
        if clip:
            self.page.get_by_label("Source").select_option(value="clip")
            self.page.locator('input[type="file"]').set_input_files(clip.resolve())
        self.click("Connect")
        self.wait(lambda: len(self.frames) >= 4 and self.previews >= 2, "live decode and simulation", 55)
        self.state("HOLD")
        assert self.frames[-1]["source"] == ("clip" if clip else "webcam")
        assert self.frames[-1]["side"] == side
        assert self.frames[-1]["stats"]["decoded_frames"] > self.frames[0]["stats"]["decoded_frames"]

    def report(self):
        samples = self.frames
        assert len(samples) >= 4 and self.previews >= 2
        span = samples[-1]["decoded_ms"] - samples[0]["decoded_ms"]
        assert self.preview_numbers.intersection(f["frame"] for f in samples), "No synchronized preview"
        assert span > 0 and all(a["frame"] < b["frame"] for a, b in zip(samples, samples[1:]))
        stats = samples[-1]["stats"]
        result = {
            "samples": len(samples), "preview_messages": self.previews,
            "decoded": stats["decoded_frames"], "size": stats["input_size"],
            "dropped_waiting": stats["dropped_waiting_frames"],
            "decoded_fps": round((samples[-1]["frame"] - samples[0]["frame"]) * 1000 / span, 2),
            "processed_fps": round((len(samples) - 1) * 1000 / span, 2),
            "tracked": sum(bool(f["observation"]["tracked"]) for f in samples),
            "both_hands": sum(f["observation"]["hands"] >= 2 for f in samples),
            "ack_round_trip_ms": describe([t for _, t in self.acks]),
        }
        result["ack_server_ms"] = describe([a["ack_ms"] for a, _ in self.acks])
        result["armed"] = sum(f["state"] == "ARMED" for f in samples)
        result["ik_error_mm"] = describe([f["robot"]["position_error_mm"] for f in samples if f["state"] == "ARMED"])
        result["rotation_error_deg"] = describe([f["robot"]["rotation_error_deg"] for f in samples if f["state"] == "ARMED"])
        for key in ("queue_ms", "pose_ms", "sim_ms", "render_ms", "age_ms"):
            result[key] = describe([f["timing"][key] for f in samples if f["timing"].get(key) is not None])
        result["decode_to_measure_ms"] = describe([f["robot"]["measured_ms"]-f["decoded_ms"] for f in samples])
        result["pose_to_measure_ms"] = describe([f["timing"]["sim_ms"] - f["timing"]["render_ms"] for f in samples if f["timing"].get("render_ms") is not None])
        matches = [f for f in samples if f["observation"]["tracked"]]
        if matches:
            ambiguous = [f for f in matches if f["observation"]["label"] != f["side"]]
            assert not ambiguous, "Selected hand changed"
            result["matched_side"] = sorted({f["observation"]["label"] for f in matches})
        print(json.dumps(result, indent=2))

    def check_directions(self):
        """Use real, decoded clip frames for every deliberate operator transition."""
        # Loop only the test input. Tracking can drop between stable windows.
        self.page.locator("video").evaluate("video => { video.loop = true }")
        mirror = self.page.get_by_role("checkbox", name="Mirror preview")
        expect(mirror).to_be_checked()
        mask = dict.fromkeys("xyz", False)
        assert self.frames[-1]["settings"]["invert"] == mask
        controls = {axis: self.page.get_by_role("checkbox", name=re.compile(f"^Invert {axis.upper()} "))
                    for axis in mask}
        for box in controls.values():
            expect(box).not_to_be_checked()

        def acquire():
            # Only the test operator may resume after an edit or tracking loss.
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                self.page.wait_for_timeout(90)
                row = self.frames[-1]
                if row["state"] == "ARMED":
                    if row["stable"] and self.frames[-2]["state"] == "ARMED":
                        return
                    continue
                if not row["stable"]:
                    continue
                label = "Resume here" if row["neutral"] or row["resume_required"] else "Start following"
                start = self.page.get_by_role("button", name=label, exact=True)
                if not start.is_visible() or not start.is_enabled():
                    continue
                count = len(self.acks)
                start.click(timeout=3000)
                self.wait(lambda: len(self.acks) > count, "deliberate resume")
                ack = self.acks[-1][0]
                if ack["ok"]:
                    assert ack["action"] == ("resume" if row["resume_required"] else "follow")
                    self.wait(lambda: self.frames[-1]["seq"] > ack["applied_seq"], "fresh calibration")
                else:
                    assert ack["reason"] in ("stable_tracking_required", "expired"), ack["reason"]
            raise AssertionError("Clip needs a longer window of stable wrist tracking")

        # Each transition changes one axis while following, including restores.
        acquire()
        for axis in ("x", "x", "y", "y", "z", "x"):
            count = len(self.acks)
            mirror.click()
            expect(self.page.locator(".feed")).to_have_class(
                re.compile(r"\braw\b" if not mirror.is_checked() else r"^feed$"))
            assert len(self.acks) == count, "Mirror sent a robot action"
            acquire()
            mask[axis] = not mask[axis]
            count = len(self.acks)
            controls[axis].click()
            self.wait(lambda: len(self.acks) > count, "direction acknowledgment")
            ack = self.acks[-1][0]
            assert ack["ok"] and ack["action"] == "directions" and ack["invert"] == mask
            assert ack["state"] == "HOLD" and ack["resume_required"]
            self.state("HOLD")
            expect(self.page.get_by_role("button", name="Resume here", exact=True)).to_be_visible()
            expect(self.page.get_by_role("button", name="Set neutral", exact=True)).to_be_disabled()
            expect(self.page.locator(".guidance")).to_contain_text(axis.upper() + " direction")
            for name, box in controls.items():
                expect(box).to_be_checked(checked=mask[name])

            # Wait past the acquisition gate; movement needs an actual button press.
            start = len(self.frames)
            self.wait(lambda: self.frames[-1]["stable"] and len(self.frames) >= start + 4,
                      "stable tracking while held", 35)
            for row in self.frames[start:]:
                if row["seq"] < ack["applied_seq"]:
                    continue
                assert row["state"] == "HOLD" and row["resume_required"]
                assert row["settings"]["invert"] == mask
                assert row["neutral"] is None and row["target"] is None
            acquire()
            print("Confirmed Hold and deliberate resume", mask)
        if self.frames[-1]["state"] == "ARMED":
            self.command("Hold")
        self.state("HOLD")
        verify_translations(self.frames)

    def check_clip(self, side, seconds):
        def tracked():
            return all(f["observation"]["tracked"] and f["observation"]["label"] == side
                       for f in self.frames[-4:])

        # This policy belongs to the test operator. The application must
        # remain held until another deliberate click after reacquisition.
        self.wait(lambda: tracked() and self.frames[-1]["stable"], "stable selected hand", 30)
        end = time.monotonic() + seconds
        clicks = losses = 0
        last = 0
        previous = "HOLD"
        seen_ack = False
        while time.monotonic() < end:
            self.page.wait_for_timeout(80)
            for row in self.frames[last:]:
                if previous == "ARMED" and not row["observation"]["tracked"]:
                    assert row["state"] == "HOLD", "Loss still armed"
                    losses += 1
                if previous == "HOLD" and row["state"] == "ARMED":
                    assert seen_ack, "Rearmed without a successful operator command"
                if row["state"] == "ARMED":
                    seen_ack = False
                previous = row["state"]
            last = len(self.frames)
            if previous != "HOLD" or not tracked() or not self.frames[-1]["stable"]:
                continue
            button = self.page.get_by_role("button", name="Resume here" if self.frames[-1]["neutral"]
                                           else "Start following", exact=True)
            if button.count() != 1 or not button.is_enabled():
                continue
            count = len(self.acks)
            button.click(timeout=2800)
            self.wait(lambda: len(self.acks) > count, "explicit arm acknowledgment")
            ack = self.acks[-1][0]
            if ack["ok"]:
                clicks += 1
                seen_ack = True
            else:
                assert ack["reason"] in ("stable_tracking_required", "expired"), ack["reason"]
        print("Deliberate starts including resumes", clicks, "tracking losses held", losses)
        moving = [f for f in self.frames if f["state"] == "ARMED" and f["target"]]
        assert moving, "No targets reached an armed simulator"
        if self.frames[-1]["state"] == "ARMED":
            self.command("Hold")
        self.state("HOLD")
        targets = [f["target"] for f in self.frames if f.get("target")]
        assert len(targets) >= 2
        joints = [f["robot"]["joints_rad"] for f in moving]
        assert any(abs(q - p) > .005 for row in joints for q, p in zip(row, joints[0]))
        print("Measured joint ranges (rad)",
              [round(max(column)-min(column), 3) for column in zip(*joints)])
        print("Measured gripper range (rad)", min(q[5] for q in joints), max(q[5] for q in joints))
        print("Requested gripper range (rad)", min(t["gripper_rad"] for t in targets),
              max(t["gripper_rad"] for t in targets))

    def check_synthetic(self, url):
        assert all(not f["observation"]["tracked"] for f in self.frames)
        second = self.page.context.new_page()
        try:
            second.goto(url)
            busy = []

            def watch(socket):
                if not urlsplit(socket.url).path.startswith("/ws/"):
                    return
                def receive(data):
                    if isinstance(data, str) and json.loads(data).get("type") == "busy":
                        busy.append(True)
                socket.on("framereceived", receive)

            second.on("websocket", watch)
            second.get_by_role("button", name="Connect", exact=True).click()
            self.wait(lambda: busy, "competing tab refused", 8)
            n = len(self.frames)
            self.wait(lambda: len(self.frames) > n + 1, "owner retained")
        finally:
            second.close()
        n = len(self.frames)
        self.wait(lambda: len(self.frames) >= n + 2, "synthetic camera continuing")
        invert = self.page.get_by_role("checkbox", name=re.compile("^Invert Y "))
        expect(invert).not_to_be_checked()
        # The checkbox waits for the controller's ACK before changing state.
        invert.click()
        self.wait(lambda: self.frames[-1]["settings"]["invert"]["y"], "Y applied while held")
        expect(invert).to_be_checked()
        self.command("Stop")
        expect(invert).to_be_disabled()
        self.state("STOPPED")
        stopped = len(self.frames)
        self.wait(lambda: len(self.frames) >= stopped + 3, "latched stop")
        assert all(f["state"] == "STOPPED" for f in self.frames[stopped+1:])
        self.command("Reset")
        self.state("HOLD")
        expect(invert).to_be_checked()
        self.command("Record")
        n = len(self.frames)
        self.wait(lambda: len(self.frames) >= n + 12, "recording")
        self.command("Finish")
        recording = self.acks[-1][0]["recording"]
        assert recording["state"] == "complete" and recording["frames"] >= 2
        self.recorded = recording["frames"]
        assert recording["dropped"] == 0
        invert.click()
        self.wait(lambda: not self.frames[-1]["settings"]["invert"]["y"], "Y restored")
        self.click("Inspect frame")
        expect(invert).to_be_disabled()
        self.wait(lambda: self.page.get_by_role("button", name="Return to live").first.is_visible(), "inspection")
        old = self.page.get_by_test_id("frame").inner_text()
        before = len(self.frames)
        self.wait(lambda: len(self.frames) > before + 2, "live stream continues under frozen sample")
        assert self.page.get_by_test_id("frame").inner_text() == old
        self.page.get_by_role("button", name="Return to live", exact=True).first.click()
        expect(self.page.get_by_test_id("frame")).not_to_have_text(old)
        print("Synchronized inspection and return to live succeeded")

    def replay(self):
        self.click("Sessions")
        self.page.get_by_role("button", name="Replay", exact=True).and_(
            self.page.locator("button:enabled")).first.click()
        frame = self.page.get_by_test_id("frame")
        expect(frame).to_be_visible()
        initial = frame.inner_text()
        expect(self.page.get_by_role("slider", name="Saved frame")).to_be_visible()
        self.click("Play")
        expect(frame).not_to_have_text(initial, timeout=12_000)
        pause = self.page.get_by_role("button", name="Pause", exact=True)
        if pause.is_visible():
            pause.click()
        slider = self.page.get_by_role("slider", name="Saved frame")
        slider.press("Home")
        expect(slider).to_have_value("0")
        expect(slider).to_have_attribute("max", str(self.recorded - 1))
        self.click("Next")
        expect(slider).to_have_value("1")
        # Live settings are now clear. Replay must use the saved flags.
        expect(self.page.locator("dt", has_text="Inverted axes").locator("..").locator("dd")).to_have_text("Y")
        print("Persisted Y inversion, playback and seeking succeeded")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:5173",
                        choices=["http://127.0.0.1:5173", "http://localhost:5173"])
    parser.add_argument("--restart-api", action="store_true",
                        help="Restart the local V2 API before replaying the generated recording.")
    parser.add_argument("--channel", default="chrome")
    parser.add_argument("--clip", type=Path, help="Private local input. Disables recording and screenshots.")
    parser.add_argument("--side", choices=["Left", "Right"], default="Right")
    parser.add_argument("--offset", type=float, default=0, help="Start a local clip at this source time in seconds.")
    parser.add_argument("--seconds", type=float, default=8)
    parser.add_argument("--directions", action="store_true", help="Exercise direction changes on a tracked local clip.")
    parser.add_argument("--screenshots", action="store_true", help="Synthetic input only.")
    args = parser.parse_args()
    if args.offset < 0 or (args.offset and not args.clip):
        parser.error("Use a nonnegative clip offset with --clip.")
    if args.directions and not args.clip:
        parser.error("--directions requires a local --clip.")
    if args.clip and not args.clip.is_file():
        parser.error("Clip file is missing.")
    if args.clip and (args.screenshots or args.restart_api):
        parser.error("Use generated input for screenshots.")
    fixtures = Path(__file__).resolve().parents[1] / ".local"
    fixtures.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=fixtures) as folder, sync_playwright() as p:
        # Exercise native getUserMedia without hardware. Chrome loops a generated luma ramp.
        pattern = Path(folder) / "generated.y4m"
        with pattern.open("wb") as stream:
            stream.write(b"YUV4MPEG2 W640 H480 F15:1 Ip A1:1 C420jpeg\n")
            for index in range(30):
                stream.write(b"FRAME\n" + bytes([60 + index * 4]) * (640 * 480)
                             + bytes([128]) * (640 * 240))
        browser = p.chromium.launch(channel=args.channel, headless=True, args=[
            "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
            "--autoplay-policy=no-user-gesture-required", "--use-file-for-fake-video-capture=" + str(pattern),
        ])
        print(browser.version, "local clip" if args.clip else "generated camera", args.side)
        context = browser.new_context(viewport={"width": 1440, "height": 960})
        page = context.new_page()
        run = Run(page)
        if args.offset:
            # Seek before the first browser frame so the requested test window
            # still traverses the application capture and signaling code.
            page.add_init_script("""
                const play = HTMLMediaElement.prototype.play
                HTMLMediaElement.prototype.play = async function() {
                    if (this.src.startsWith('blob:') && !this.dataset.checkedStart) {
                        this.dataset.checkedStart = "yes"
                        if (!this.readyState)
                            await new Promise(resolve => this.addEventListener('loadedmetadata', resolve, {once:true}))
                        if (this.duration <= """ + json.dumps(args.offset) + """)
                            throw Error("Clip offset exceeds duration")
                        const seek = new Promise(resolve => this.addEventListener('seeked', resolve, {once:true}))
                        this.currentTime = """ + json.dumps(args.offset) + """
                        await seek
                    }
                    return play.call(this)
                }
            """)
        page.goto(args.url)
        assert page.url.rstrip("/") == args.url, "Operator origin changed"
        run.connect(args.side, args.clip)
        if args.directions:
            run.check_directions()
        elif args.clip:
            run.check_clip(args.side, args.seconds)
        else:
            run.check_synthetic(args.url)
            if args.screenshots:
                directory = Path(__file__).resolve().parents[1] / ".local"
                directory.mkdir(exist_ok=True)
                for width, height in ((1440, 960), (1366, 768), (390, 844)):
                    page.set_viewport_size({"width": width, "height": height})
                    # Absolutely positioned images must not collapse their flex parent.
                    for view in (".stage", ".feed"):
                        region = page.locator(view).bounding_box()
                        assert region and region["height"] >= 120, (width, view, region)
                    bounds = page.locator(".directions").bounding_box()
                    assert bounds and (width < 760 or bounds["y"] + bounds["height"] <= height), bounds
                    page.screenshot(path=directory / f"dashboard-{width}.png", full_page=True)
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.set_viewport_size({"width": 1440, "height": 960})
        run.report()
        run.click("Disconnect")
        # Let ASGI release the previous single-operator lease and join the CPU child.
        page.wait_for_timeout(2200)
        if not args.clip:
            invert = page.get_by_role("checkbox", name=re.compile("^Invert X "))
            invert.check()
            page.reload()
            expect(invert).to_be_checked()
            for _ in range(3):
                run.connect(args.side, None)
                assert run.frames[-1]["settings"]["invert"] == dict(x=True, y=False, z=False)
                run.click("Disconnect")
                page.wait_for_timeout(2200)
                expect(page.get_by_role("button", name="Connect", exact=True)).to_be_enabled()
            if args.restart_api:
                root = Path.cwd()
                subprocess.run(["docker", "compose", "restart", "api"], check=True, cwd=root)
                subprocess.run(["docker", "compose", "up", "-d", "--wait", "--no-recreate", "api"],
                               check=True, cwd=root)
            # Preserve the browser's owner cookie but discard all tab memory
            # and cached frames. Playback must come from the persisted tracks.
            fresh_page = context.new_page()
            saved = Run(fresh_page)
            saved.recorded = run.recorded
            page.close()
            fresh_page.goto(args.url, wait_until="networkidle")
            saved.replay()
            assert not saved.errors, saved.errors
            assert not saved.frames, "Replay recomputed live motion"
            fresh_page.close()
            print("Reconnects verified: 3")
        assert not run.errors, run.errors
        browser.close()


if __name__ == "__main__":
    main()
