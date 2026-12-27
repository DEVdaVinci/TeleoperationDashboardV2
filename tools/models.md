# Local model setup

From the V2 root, run `python tools/models.py` once online, or use
`python tools/models.py --source <folder>` with an existing local model folder.
The command stages the 21 files in `models/`, checks each SHA-256 before use
and refuses mismatched files. Mount this directory read-only as `/models`.
For a native backend, point `MODEL_DIR` at that folder.

- [The Robot Studio SO-101 MJCF and meshes](https://github.com/google-deepmind/mujoco_menagerie/tree/main/robotstudio_so101) use [Apache-2.0](https://github.com/google-deepmind/mujoco_menagerie/blob/main/robotstudio_so101/LICENSE).
  The setup script pins the Menagerie revision and verifies the XML and all 18 meshes.
- Google MediaPipe [Hand Landmarker](https://developers.google.com/edge/mediapipe/solutions/vision/hand_landmarker)
  and [Pose Landmarker Lite](https://developers.google.com/edge/mediapipe/solutions/vision/pose_landmarker)
  use float16 revision 1. The [hand](https://storage.googleapis.com/mediapipe-assets/Model%20Card%20Hand%20Tracking%20%28Lite_Full%29%20with%20Fairness%20Oct%202021.pdf)
  and [BlazePose](https://storage.googleapis.com/mediapipe-assets/Model%20Card%20BlazePose%20GHUM%203D.pdf)
  model cards specify Apache-2.0. The task bundles include detector stages.
  Obtain the exact bundles from Google for local use. This repository distributes
  code and checksums only.

## Motion checks

With the Python dependencies installed and models mounted, run
`python -m unittest discover -s backend -p test_motion.py`. On Linux set
`MUJOCO_GL=osmesa`, `PYOPENGL_PLATFORM=osmesa`, and `LIBGL_ALWAYS_SOFTWARE=1`
before launching Python. The physics tests require the SO-101 XML and meshes.
The camera test runs both CPU estimators against an empty image.

Raw x points toward the operator's left and raw y points down. A mirrored
preview corresponds to the operator view of the simulator facing +X.
After neutral, the middle-knuckle offset drives Y and Z. An increase in
apparent palm span requests more +X. The orientation request uses the change
in the wrist-to-knuckle frame, and the pinch uses the thumb-tip to index-tip
distance relative to palm width. Large angular jumps are rejected. A bounded
servo ramp and reduced orientation weight for large residuals protect
position accuracy. The simulator reports its measured residual against the
mapped request, including requests that five arm joints cannot realize.

## Optional private fixture audit

Set `MODEL_DIR` for a native run. Supply read-only paths with
`python tools/models_audit.py <landmark-folder> --boards <checkerboards> --left <video> --right <video>`.
Supply only the landmark folder to test the saved estimates. It must contain
`left.npz` and `right.npz` with ms, uv, world, label and hands arrays.
No file outputs are produced. Original frames and landmarks stay local.

An offline CPU check with Windows Python 3.12, MuJoCo 4.2.0 and MediaPipe
1.5.0 matched 20/20 right frames near 18 seconds and 19/20 left frames near
15 seconds in two 1080p prerecorded samples. A wrist match with the wrong
hand label was rejected. Relative neutral mapping with a new neutral
after gaps over 100 ms yielded the following offline simulation residuals
at 15 Hz. This audit exercises physics independently from the operator
state machine and its explicit rearm requirement.

| Selected side | Accepted / samples | Position p50 / p90 (mm) | Rotation p50 / p90 (degrees) |
| --- | ---: | ---: | ---: |
| Right | 541 / 753 | 10.72 / 16.71 | 27.96 / 46.17 |
| Left | 630 / 790 | 9.36 / 18.11 | 22.23 / 59.09 |

Of 105 right samples at 30–37 s, 58 had zero hands and 16 wrist matches
had a conflicting label. At 46–46.5 s all eight matched with the correct
label, yet the previous orientation-weighted solver reached the roll
limit. Left 28–30 s lost both detections in 22/30 samples, with the
previous simulation reaching 210 mm error after reacquisition. Live use
requires fresh tracking, recentering and a deliberate arm after loss.

Of 17 checkerboard images, 14 matched the 1920×1080 clips. Eleven yielded a
9×7 grid with 0.497 px reprojection RMS. The fitted focal lengths were
1259 and 1260 px. We compared matched samples no more than 100 ms apart
using the same palm span and a five-point iterative PnP estimate with a
0.2 robot/hand displacement ratio. We excluded implausible wrist depths,
rotations above 0.9 rad and mean reprojection errors of 10 px or more.
Median absolute adjacent movement was 4.54 vs 4.92 mm on 501 right pairs
and 5.28 vs 6.48 mm on 597 left pairs, span then PnP. This measures
variation. Neither clip provides ground truth for hand depth. Live depth
and translated camera landmarks remain approximate.
