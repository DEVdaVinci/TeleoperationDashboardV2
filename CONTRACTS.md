# How the station runs

One Daphne process owns one station. Django 6 and PostgreSQL serve sessions and metadata. A single operator can send actions. The camera and preview receive separate one-use tokens scoped to that operator's browser session. The simulator runs in an independent Python process. CPU inference runs on one thread per stream.

```mermaid
flowchart LR
  U[Chrome operator] <-->|Control and ACK| D[Django Channels]
  U -->|WebRTC video| A[aiortc]
  A --> Q[Latest RGB frame]
  Q --> W[MediaPipe Hands and Pose]
  W --> C[Mapper and interlock client]
  C <-->|Local pipe| P[MuJoCo CPU process]
  D <--> C
  C --> J[Joined frame]
  J -->|JPEG pair| U
  J -->|Bounded queue| R[Optional recorder]
  R --> F[Local files]
  R --> B[(PostgreSQL)]
  B --> H[DRF history]
  F --> H
  H -->|Saved samples| U
```

The host exposes Vite on 127.0.0.1:5173 and TURN on 127.0.0.1:3478 TCP. Vite proxies REST and three WebSocket routes. TURN relay UDP stays on the Docker bridge. Use a single ASGI worker. Scaling the process would need an external coordinator for simulator ownership. The UI is for a private loopback demo.

## Data boundaries and checks

- **Connection.** GET /api/health/ verifies SQL and initializes a Django session. The browser opens /ws/control/ with side Left or Right, source webcam or clip and translation gain 0.5, 0.75 or 1. Origin and session checks precede the exclusive operator claim. The ready message carries random session and stream IDs plus separate preview and camera claims. Another tab receives busy. A new stream starts held.
- **Media.** /ws/camera/ authenticates with the camera role token. Browser and aiortc exchange a complete offer and answer with matching request ID. One unmirrored video track, no audio or data channel. The receiver timestamps every decoded frame with monotonic milliseconds before inference. If frames 2 and 3 arrive while 1 is running, only 3 remains waiting. The observation worker consumes RGB uint8 HWC on a dedicated executor. The PTS is source-relative. Frame age begins at decode on the host. It excludes exposure, uplink and browser presentation.
- **Perception.** Pose indexes 11,13,15 or 12,14,16 supply shoulder, elbow, wrist and visibility. Wrist distance in image-width units and hand label jointly select one of at most two hands. The mirrored display is separate. A selected wrist can anchor a brief continuation for one confident nearby hand. The anchor expires after 300 ms and cannot renew itself. A missing or conflicting hand clears it. Three consecutive confirmed frames are required before neutral or arming. Rejected frames still update timing, reason, simulation and preview.
- **Geometry.** Observation.uv uses normalized raw image XYZ. The vertical ratio is height / width. Wrist-relative 3D points and estimated camera points are meters. In the robot base +X is forward, +Y is robot-left, +Z is up. XYZ uses meters, quaternion XYZW, joint angles radians. The neutral stores the measured tool and palm frame. With the default directions at 960×540, a 0.10 decrease in raw image x requests −46.08 mm Y before smoothing. The first step is −21.1968 mm at full scale. The maximum translation increment is 25 mm per sample. Apparent palm span controls forward displacement, and relative palm rotation requests full orientation. Thumb-index gap divided by palm width controls opening over 0–1.45 rad. The synthetic neutral in test_contracts.py requests 0.725 rad. Depth remains an approximation.
- **Actions.** Browser sends an action and strictly increasing safe integer seq over the owner socket. ACK includes seq, accepted status, disposition, simulator state and processing time. Follow captures the measured tool and current hand and then arms inside one controller lock. Manual neutral and arm remain independently testable. Stop requires reset, a new neutral and a new deliberate start. Hold resets robot actuator goals to measured joints. The fixed step applies at most 0.022 radians toward the joint request per step.
- **Interlock.** Each local RPC carries owner and stream, frame, decoded timestamp, command sequence, calibration version and optional validated target. The simulator validates these independently. Duplicate frames, nonfinite data and expired targets reject motion. A target decoded at 1000 ms has expired by 1501 ms. The physics thread polls at most 5 ms between checks and invalidates the goal when its 500 ms lease expires, even if the renderer, parent or return pipe stalls. The operator heartbeat runs every 400 ms. A 1500 ms heartbeat gap or unacknowledged preview prevents motion. Lost tracking immediately holds at measured feedback. Reappearance alone never resumes.
- **IK and measured state.** Five rotational axes cannot meet every six-dimensional pose. Position-priority damped least squares reduces rotation weight if the initial position residual exceeds 38 mm. MuJoCo steps independently using the XML timestep and measures the site after actuator control. The renderer consumes a detached measured snapshot. The robot image includes request and measurement marks. Preview and replay use those same joints.
- **Return.** /ws/control/ carries typed action replies, status and frame telemetry. /ws/preview/ accepts a role token, then sends at most one unacknowledged binary pair at a time. Four big-endian length bytes precede a JSON header with frame and camera byte count. Camera JPEG and simulator JPEG follow. The browser joins on frame within the current connection, then acknowledges the number. Inspection holds the simulator and copies the displayed sample. A stream end invalidates tokens, closes the peer and joins the process. The next connection needs a new neutral.
- **Storage.** Django models persist metadata, command ACKs, state events and per-take seek indexes. A bounded writer thread persists each opted-in telemetry sample, robot and camera JPEG, plus events. The manifest contains relative milliseconds, frame number, file offsets and lengths. It is published at the first sample, every sixteenth sample and on close. PostgreSQL records the latest checkpoint. Playback reads the saved sample and both images by owner, recording UUID and index. A missing track produces a visible replay error. No estimator, controller or simulator is used for playback.

## Movement directions

For either hand the mapper converts changes from neutral on the 960-wide reference grid to robot-base meters with `(0.0026 × Δspan, 0.00048 × Δx, −0.00072 × Δy)`. In the standard robot view a larger span requests +X away from the camera, operator right requests −Y and lifting requests +Z. For each true flag the mapper negates that component exactly once before gain, workspace limits and smoothing. Inverting Y alone changes the example above to +46.08 mm Y before smoothing. The wrist orientation and grip use the original hand geometry. Preview mirroring is local to the display.

On `/ws/control/` send a complete replacement such as `{"seq":7,"action":"directions","invert":{"x":false,"y":true,"z":false}}`. All three keys require JSON booleans. Partial maps, extra fields, numbers and repeated sequence numbers are invalid. Sending the current map leaves motion unchanged. Command replies include `invert`, `resume_required` and the simulator’s `applied_seq`. Live frames include `settings.invert` and `resume_required`. The browser reapplies saved choices on connection while held.

The controller serializes changes with tracking. A changed map holds the simulator at measured joints and clears the previous target, hand reference and tracking streak. Stop stays latched. With a prior reference, the controller rejects ordinary follow, manual neutral and arm until the operator chooses **Resume here** (`{"seq":8,"action":"resume"}`). After three fresh wrist matches, resume pairs the current hand with the held tool and starts at the measured gripper opening. Tracking recovery and further edits leave the gate held.

## Boundaries in the code

The Python contract and synthetic fixtures are in [contracts.py](backend/contracts.py) and [test_contracts.py](backend/test_contracts.py). The React frame contract lives in [types.ts](frontend/src/types.ts). The fixture, lease, media, vision, physics, Django and history suites run against the same deployed dependencies and PostgreSQL. Operator command numbers belong to the browser, and simulator sequence numbers count RPCs including observations. A display can skip a sample if the receiver is behind. The recorder has its own queue, skip counter and index.

## Limits at the application boundary

The wrist in image space anchors at most 300 ms of single-hand association. It cannot initialize a reference during that interval. Short association bridges still require a detected, nearby hand with the requested label. A confirmed loss leaves the gate held. Arm can use the existing calibration if the operator deliberately chose manual reference mode. The main start and resume path takes a fresh hand pose before arming.

Neutral-relative mapping uses the palm center near joint 9 and the longest palm span. At 1× the forward request is 2.6 mm per pixel of span change on the 960-wide reference grid. Up adds 0.72 mm per pixel of upward movement. Reach scales the delta by 0.5, 0.75 or 1. The requested XYZ workspace in meters is [0.08,0.41] × [−0.25,0.25] × [0.015,0.41]. A 0.46 translation blend precedes the 25 mm rate bound. Orientation uses a 0.33 blend, a 0.20 rad step cap and a 2.35 rad innovation gate. The gripper blends 0.55 of a normalized new request. These constants are in motion.py. The contract fixture is in backend/test_contracts.py.
