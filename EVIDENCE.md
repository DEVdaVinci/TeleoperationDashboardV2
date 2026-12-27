# Acceptance evidence

## Movement directions

Chrome exercised fresh estimation on two local, prerecorded hand clips. Only the test input looped. The right-hand run returned 175 joined frames (95 tracked, 11 with both hands visible) at 4.18 processed frames/s. The left-hand run returned 141 joined frames (99 tracked, 17 with both hands visible) at 4.10 processed frames/s. The two runs used the CPU containers, isolated test operator and local relay described below. The camera was not used. Private inputs had recording and screenshots disabled.

- Each run checked defaults, X, Y, Z and X+Z against displacement from the fresh hand reference in raw decoded landmarks. The browser checked the sign of each meaningful translation step against the clipped request. The step counts by mask for X/Y/Z were 9/9/9, 3/3/3, 3/3/3, 2/2/2 and 3/3/3 for Right and 9/9/9, 3/3/3, 3/4/4, 2/2/2 and 3/3/3 for Left. Those counts concern requests. Separate MuJoCo tests measured tool motion.
- Twelve edits across the two runs received Hold acknowledgments. With tracking stable again, no command target was present until a deliberate **Resume here**. Each edit named the changed axis. Each preview flip left the motion command count unchanged.
- The CPU simulation ran 96 comparisons (2 hand geometries × 8 masks × 3 axes × 2 directions). Each signed displacement exceeded 2 mm relative to a simultaneous-length stationary simulation. An initial displaced-pose regression exposed a 0.02594 rad actuator goal shift from inverse kinematics. Advancing the physics clock by 15 ms between controller requests exposed residual drift in the first pose comparison. Resume now latches measured joints on the simulator thread after owner, sequence, reference and time checks. The next live sample starts from updated feedback. The regression checks all six goals and the first 5 ms control step after a changed hand pose and pinch during Hold. With the next hand observation stationary, the arm keeps its latched goals while the jaw responds to pinch.
- Live confirmation on the updated build remains with the operator. Hand size is a depth cue. Tilting or curling the hand can change the inferred approach even without translation.

Run one case at a time on an unoccupied station. Use a tracked section of each local fixture.

```powershell
python e2e/browser.py --clip $RightFixture --side Right --offset 17 --directions
python e2e/browser.py --clip $LeftFixture --side Left --offset 12 --directions
```

## What moved

In the operator-assisted physical webcam trial, the original right-hand UI received 2,031 decoded frames at 960×540 and processed 1,029. There were 664 selected-hand matches and eight frames with two detections. The operator set neutral, armed twice and returned to Hold twice during tracking loss. Across 21 armed samples the measured joint ranges, in joint order, were 0.150, 1.104, 0.658, 0.127, 0.068 and 1.148 radians. Motion reached simulated actuators. This trial predates the new controls and occlusion handling.

The left physical test window closed before a command was received. The operator reported difficulty finding the controls, inferring when to resume and keeping all landmarks visible. This led to simultaneous landmark and robot panels, one explicit start or resume at the measured pose, selected-wrist guidance and an optional manual reference. The updated controls were tested using fresh estimation on recorded inputs. Both-hand physical control remains a manual acceptance item.

## Browser measurements

The latest browser measurements below use Chrome 138 via Playwright on Windows, CPU-only Linux containers in Docker Desktop, one Daphne process, a shared local TURN bridge, MediaPipe CPU and MuJoCo 3.3.7 with Mesa OSMesa software JPEG return at 448×288. A separate station tab was still occupying the normal operator slot. A disposable acceptance process used a dedicated database in the same PostgreSQL container, the built UI and read-only models. Chromium resolved only the test origin to a loopback test port. That isolates browser ownership while sharing CPU. These are laptop observations under load.

| Input | Processed / decoded | Latest slot skips | Matched hand | Two detections | Armed | Decode / processed Hz |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Generated Y4M via getUserMedia, 640×480 | 40 / 124 | 84 | 0 | 0 | 0 | 15.07 / 4.78 |
| Right local clip, 960×540 | 103 / 476 | 373 | 62 | 2 | 43 | 20.73 / 4.45 |
| Left local clip, 640×360 | 75 / 519 | 444 | 55 | 9 | 13 | 28.68 / 4.10 |

The generated video is a luminance pattern. It exercises real capture and decode, real failed-hand detection, commands, rendering and recording. Private clip tests disable recording and screenshots. Clip metrics cover startup through the last sampled control frame, including held intervals. Waiting frames are intentionally overwritten during inference. Each processed sample had a matching preview number in these runs. A skipped frame count measures waiting-slot replacement, independently of packet loss.

Each latency cell gives median / nearest-rank p95 in ms. Sample counts for frame timings equal the processed counts above. Use the report printed by [the browser test](e2e/browser.py) to compare future runs.

| Endpoint | Right | Left |
| --- | ---: | ---: |
| Decode to worker start | 28 / 54 | 21 / 42 |
| CPU pose and hand estimation | 116 / 157 | 128 / 198 |
| Mapper and RPC to measured sample, excluding render | 5 / 14 | 4 / 13 |
| Renderer and JPEG | 87 / 126 | 83 / 164 |
| Simulator request through image return | 93 / 131 | 89 / 171 |
| Decode to measured state | 154 / 211 | 160 / 245 |
| Decode to joined result ready before WebSocket send | 241 / 330 | 244 / 395 |
| Browser command send to ACK receipt | 27.44 / 100.76 (4) | 19.49 / 144.35 (7) |
| Server receive to ACK construction | 17.5 / 97 (4) | 15 / 139 (7) |

The generated run's five ACK round trips were 17.78 / 98.31 ms. The webcam trial processed 5.42 samples/s from 10.66 decoded FPS. Over 1,029 webcam samples, frame age was 229 / 314 ms, estimator time 99 / 140 ms and simulator return 75 / 104 ms. Five server ACKs took 14 / 56 ms. The physical trial used the earlier worker timing that included worker overhead. The playback tool opens the two saved JPEGs and the saved telemetry snapshot. It never reruns IK or vision.

### Interpretation

- The timing origin is host decode. Queue age includes conversion and dispatch. The pose timer starts in the worker. The simulator response includes the process crossing, IK and actuator tick when armed. The renderer time is included in that round trip. Pose-to-measure subtracts rendering from each frame's simulation interval before computing percentiles. The result includes scheduling and pipe overhead. Decode-to-measure uses the child monotonic timestamp. These intervals exclude exposure, WebRTC receive latency before decoding, final display and mechanical settling time. Playwright counts the browser WebSocket send/receive pair with a matching command number.
- Right used a 17 s seek and ~22 s after the stable-hand gate. Three starts including resumes, one tracking loss verified held, measured wrist roll spanned 0.39 rad. Opening varied 0.010–0.401 rad. Left used 12 s and ~17 s, seven starts, five tracking losses verified held, 0.158 rad wrist roll span and 0.515–1.459 rad measured gripper range. Hand labels agreed with the chosen side for every accepted sample. Both clips drove all six measured joints.
- Over 43 armed right samples position residual was 6.82 / 11.68 mm and rotation residual was 4.80° / 22.47°. Over 13 armed left samples the same values were 14.26 / 30.42 mm and 6.56° / 19.68°. These compare the measured simulated site against a filtered request. They cannot establish accuracy of reconstructed human motion.
- The left trial initially timed out while tracking fluctuated. An early tracking loss left a second trial with too few moving samples. The adjusted harness waits for stable data and deliberately uses the resume control after a fresh match. The application never performs that click automatically. These short runs cover small, selected parts of the recordings. The [read-only audit](tools/models.md) covers the longer baseline and reported failure windows.
- Monocular depth, cropping and hand identity are the main limitations. Rotation can imitate reach by changing apparent palm size. The two-hand gate prioritizes a unique wrist match and will pause on disagreement. The SO-101 cannot independently realize all three translation and three orientation components. CPU frame delivery is visibly slower than the input video. P95 estimates from four or seven actions reflect essentially the largest observation.

## Verification and reproducibility

The project runs software rendering with OSMesa, Mesa llvmpipe, no GPU allocation. The Linux render fixture checks nonempty JPEG output, view directions, framing and detached measured state. Separate blocked-render and pipe tests drive the physics lease past expiry. A process termination test kills the simulator process, waits for the owner to release and checks a different stream starts held. The lease suite additionally covers ambiguous motion, association, duplicate sequence, non-finite data, camera loss, preview backpressure, heartbeat expiry and worker cancellation.

Chrome exercised a second competing tab, a latched Stop, reset, local opt-in recording, freeze inspection while new telemetry continued, three reconnects, saved playback, Next and slider seeking. Earlier operator-path testing restarted the API before replay and retained the browser session. PostgreSQL tests cover independent owners, storage limits, interrupted writes and checkpoints. A first negotiation sometimes ended before an SDP answer. The camera reports the failed phase, and a fresh connection releases the previous media peer.

Run these from the checkout in a free station. Supply fixtures as read-only paths, and keep screenshots off for either private clip.

```powershell
python e2e/browser.py --screenshots --restart-api
python e2e/browser.py --clip $RightFixture --side Right --offset 17 --seconds 22
python e2e/browser.py --clip $LeftFixture --side Left --offset 12 --seconds 17
```

## Portfolio evidence

- Implemented a local streaming and simulation service in Django Channels, aiortc, MediaPipe and MuJoCo. Measured two recorded browser runs with 178 synchronized robot and camera results and explicit hold on all six observed armed-to-missing transitions.
- Built an indexed Motion JPEG and JSONL recorder with PostgreSQL metadata, owner-scoped replay, incomplete-write handling and synchronized seek. Verified playback and three reconnections in Chrome. Each take is bounded by bytes and disk reserve.
- Built a simulated motion interlock with frame deadlines, an independent fixed-step process, calibration versions and latched stop. Automated failures include an unresponsive viewer, a competing operator, an obsolete stream and a terminated simulator.
