# Relay · Local teleoperation station

Control one simulated SO-101 with one hand. A camera tracks the operator, MuJoCo computes the motion, and the dashboard returns measured joints, images and tracking status. The other hand stays available for the mouse. There is no hardware interface.

## Start on Windows

Use PowerShell at the V2 checkout, Docker Desktop set to Linux containers, Windows Python 3 for staging and a current Chrome or Edge. Use a normal browser profile so camera permission and session history survive reloads. The first run needs internet access for images, wheels and checksum-verified model downloads.

```powershell
python tools/models.py
docker compose config --quiet
docker compose up --build --wait -d
docker compose ps
curl.exe http://127.0.0.1:5173/api/health/
Start-Process http://127.0.0.1:5173
```

When the 21 files already exist in a local model directory, `python tools/models.py --source <folder>` stages just those files. The service mounts `models/` read-only. See [model provenance, licenses and depth trials](tools/models.md).

## First movement

1. Choose **Left** or **Right** for your own hand. Select Webcam and click **Connect**. Allow camera access. The robot starts in HOLD. **Local clip** is a labeled test path for an existing video on this computer.
2. Show your palm, fingers and wrist. Match the mirrored camera overlay to your own movement. A visible elbow helps the arm overlay. A cropped shoulder or elbow is allowed when the selected wrist is unambiguous.
3. Relax your hand where you want to start. After three fresh wrist matches, click **Start following**. This pairs the hand with the robot's measured position and enables motion. Look for ARMED and the guidance above the two views. The palm can start at any comfortable angle.
4. Move to your right, up and toward the camera. Watch the requested ring and measured dot, wrist rotation and grip indicator. Pinch thumb and index to close. Try 0.5× reach if you have a small workspace. The translation scale is set before connecting.
5. **Hold** pauses motion. The tracking message explains why automatic Hold occurred. Bring the selected hand into a comfortable position, wait for stable landmarks and press **Resume here**. This recenters at the held pose. Bringing a hand back into view alone leaves motion held.
6. **Stop** latches. **Reset** unlocks the station and clears calibration. **Disconnect** releases ownership, the camera and the preview. Select the other side while disconnected. For a manual calibration, **Set neutral** saves the hand-to-tool reference in Hold. **Arm** uses that saved reference.

The simulation estimates depth from apparent hand size. Keep the palm angle fairly constant for depth checks. Use **Inspect frame** to hold and inspect the same frame across views. The second row shows the measured tool pose, full requested pose, solver limits and six joint positions. Use the **?** control for movement instructions.

## Movement directions

Both hands use the same robot axes. By default all **Invert** boxes are clear. The browser remembers your choices for this dashboard address when local storage is available. Clear all three to restore the defaults.

| Axis | Move your hand | Default tool movement | With this axis inverted |
| --- | --- | --- | --- |
| X · Forward / back | Toward the webcam | Forward, away from the robot-view camera (+X) | Back toward the robot-view camera (−X) |
| Y · Right / left | To your right | To the robot’s own right (−Y) | To the robot’s left (+Y) |
| Z · Up / down | Up | Up (+Z) | Down (−Z) |

Move the opposite way for the opposite result. You can invert any combination of axes. Wrist rotation and pinch keep their usual controls. **Mirror preview** flips the camera image and its landmarks only.

### Quick movement check

1. Clear all three boxes. Try the three movements above one at a time, returning to center after each.
2. While following, check **Invert** for one axis. Look for **HOLD** and the changed axis in the banner. Reposition your hand and check that the tool stays put.
3. Keep your hand steady and click **Resume here**. Your current position becomes the new reference. Repeat the three movements. Only the checked axis should reverse.
4. Try each axis separately and two together. Toggle **Mirror preview** and repeat the same physical movement. The robot should still go the same way. Disconnect, choose the other hand and repeat.

## When motion looks stuck

Read the banner next to the main button. **HOLD** means the service keeps the joints at their measured state. If the hand overlay moves while the arm remains held, use **Start following** or **Resume here** once stable. A robot with the flag **ARMED** accepts fresh targets. The reach-limit message and pose error explain when a request is outside the arm’s useful range. Start with 5–10 cm of lateral movement. Holding a hand stationary after pairing should leave the tool close to the pairing point.

The robot and annotated camera share the workspace. **Hide landmarks** hides the overlay on the camera view. **Inspect frame** pauses motion for a synchronized close look. In Chrome use Ctrl+0 to restore normal scale and Ctrl+minus to shrink if necessary. Use one ordinary tab. Close the previous connection via **Disconnect** before testing from another tab. A browser with a camera permission prompt can hold the operator slot until startup expires. Camera access is released on disconnect.

Tracking pauses when identity is unclear. If both hands are visible, keep wrists apart. The orange arm trace can disappear while the hand remains usable. Wrist matching drives motion. When tracking is ready but the arm remains held, recentering with a deliberate start avoids a jump to the old target. **Translation scale** changes the size of XYZ movements. The default is 1×. Hold and Disconnect let you change side or reach safely.

## Capture and replay

Recording starts only on **Record**. It saves matched source JPEGs, MuJoCo JPEGs and frame data inside a local named volume. The camera preview starts mirrored. The saved camera frame is raw in orientation and JPEG-compressed. Audio is disabled. The CPU worker drops superseded input before inference.

Click **Finish**, wait for the frame count, then **Disconnect → Sessions → Replay**. Play, pause and seek through the stored samples. Each image pair and its telemetry use one index entry. Reload using the same hostname and browser profile. Clearing the station cookie or switching from 127.0.0.1 to localhost switches history owners.

Closing the stream mid-take marks it incomplete. An interrupted process can leave up to 15 recent samples outside the last persisted checkpoint. The cap is 256 MiB per take with a 256 MiB disk reserve. The UI displays used space and skips. Session metadata and operator events persist even with recording off.

## Stop and restart

```powershell
docker compose stop
docker compose up -d --wait
docker compose down
```

Both stop commands preserve the named PostgreSQL and recording volumes. Disconnect before restarting. The new controller requires fresh tracking and explicit arming. To check a startup issue, run `docker compose logs --tail 60 api ui turn`. For an occupied station disconnect in the other tab. For a camera error, check browser permissions and close competing camera applications. The browser returns the actual capture and transport failures. If the bridge subnet overlaps an existing project, set TELEOP_SUBNET to an unused private /28 before creating this project.

## Reproduce the checks

```powershell
docker compose exec -T api python manage.py makemigrations --dry-run --check
docker compose exec -T api python manage.py migrate --check
docker compose exec -T api python manage.py test --noinput
npm.cmd ci --prefix frontend
npm.cmd test --prefix frontend
npm.cmd run build --prefix frontend
python -m venv .venv
.venv\Scripts\python.exe -m pip install playwright==1.56.0
.venv\Scripts\python.exe e2e/browser.py --screenshots --restart-api
```

The browser test uses installed Chrome and a generated camera pattern. Run it with the station free. It creates one synthetic recording. The restart flag restarts the API for the replay check. With an optional private clip, use `python e2e/browser.py --side Left --clip <mp4> --seconds 14`. Clip checks use Chrome's local file input, simulate from newly decoded video and disable recording and screenshots. Tests and CPU benchmarks share the laptop, so run them in sequence.

See [architecture and contracts](CONTRACTS.md), [acceptance evidence](EVIDENCE.md) and [milestones](MILESTONES.md).
