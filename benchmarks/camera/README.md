# Camera and gesture qualification

Run these checks from the repository root with the webcam Python environment and the models staged by `Start-VrmWebcam.ps1`.

```powershell
bin/webcam/venv/Scripts/python.exe -B benchmarks/camera/verify_models.py
bin/webcam/venv/Scripts/python.exe -IsB -m unittest discover -s prototypes/webcam -p "test_camera*.py"
bin/webcam/venv/Scripts/python.exe -EsBu prototypes/webcam/preview.py --probe 3
```

The first command downloads seven SHA-256-identified public MediaPipe test images and decodes them in memory. On November 30, 2026 the shipped hand models recognized the fist, upright point, rotated point and open hand. The victory and thumbs-up fixtures produced a neutral gesture. The portrait produced one YuNet face and no hand. The other six fixtures produced no face. These are independent still-image checks. They do not measure moving-hand accuracy, user calibration accuracy or false activations per hour.

The second command exercises Windows process ownership with a simulated indefinitely blocked camera. Tests cover open and read deadlines, cancellation during a read, successful frame delivery on a replacement owner, and forced host termination while the camera owner is blocked. Windows reported that the owned process had exited after host termination. These tests run without a camera. Ten camera tests passed after adding interrupted-calibration and rotated-coordinate regression coverage.

The third command opens the configured DirectShow device and runs normal face tracking without displaying or saving images. The November 30 three-second run on camera index 0 received 46 frames and detected no faces. USB unplug and replug were not exercised.

## Temporal replay

On Windows, run from the repository root with the shipped webcam environment, staged ONNX models and the repository's .NET SDK.

```powershell
bin/webcam/venv/Scripts/python.exe -Bu benchmarks/camera/verify_temporal.py
dotnet run --project benchmarks/gestures/GestureChecks.csproj
```

The first command downloads 32.2 MB once, verifies SHA-256 digests on every run and decodes the recordings locally. Use `--cache <directory>` to choose a cache. The replay feeds timestamped frames through `HeadTracker.track` and `HandWorker.run`, including the shipped YuNet, palm and landmark networks and the worker's lost-hand grace period. It sends published samples through the production C# window gesture reducer with a test app in the middle of three zones. It uses a deterministic clock and opens no webcam or visible app window.

### Recordings and attribution

- Intel IoT DevKit published the two 12 fps head-pose demonstrations under Creative Commons Attribution 4.0 International. The benchmark replays the recordings, selects excerpts and crops the left eighth of the first recording for an empty-wall negative. [Recordings](https://github.com/intel-iot-devkit/sample-videos/tree/57978890822836f2b4743852f04f62fc511757e4) · [License](https://github.com/intel-iot-devkit/sample-videos/blob/57978890822836f2b4743852f04f62fc511757e4/LICENSE)
- The TensorFlow.js Models contributors published the 25 fps ASL hand-motion fixture and its per-frame landmark reference in their Apache-2.0 repository. The source video shows one hand signing against a plain background. The gesture labels below are VRM annotations of visible hand shape. The upstream landmarks are model references. [Fixtures](https://github.com/tensorflow/tfjs-models/tree/c731b9ebbd6f4c9e8bf99b0df76bbdbf9c25b07f/hand-pose-detection/test_data) · [License](https://github.com/tensorflow/tfjs-models/blob/c731b9ebbd6f4c9e8bf99b0df76bbdbf9c25b07f/LICENSE)

### Head tracking

On November 30, 2026, with OpenCV 5.0.0 and NumPy 2.4.6, the replay exposed an interrupted-calibration bug. Seven off-center face samples survived four seconds of face-free frames. Tracking started on return frame 3 (zero-based) with a biased neutral. One lateral tilt produced the wrong sign. The tracker now discards incomplete calibration after the existing 0.45-second face-loss interval. Tracking started on return frame 10, after ten fresh samples. Established calibration survived the subsequent absence. During that absence every published eye position equaled the last seen position. At 12 Hz the tracker reported hold on absent frame 5 and AWAY on frame 36. It resumed tracking on the first returned face and reported PRESENT on return frame 6.

Strong lateral tilts also made an upright-only detector report AWAY while the subject remained in view. After a recent miss, VRM tries upright and ±45° orientations across successive frames, retaining an orientation that finds the face. It restores eye coordinates to the original camera image and returns to upright after the normal face-loss interval. Each frame still costs one network evaluation. In the 320-frame head-motion excerpt, detections rose from 196 to 314. Frames reporting AWAY fell from 69 to 6, all six during the normal return debounce. Published median horizontal positions were +0.208 m for the image-left tilt and −0.203 m for image-right. These values test direction. The recordings have no physical translation ground truth.

| Complete sequence | Frames | Upright face detections | With roll recovery |
|---|---:|---:|---:|
| First head performer | 1,615 | 1,479 | 1,597 |
| Second performer, same studio | 1,604 | 1,567 | 1,587 |
| Hand-only negative after a tracked tilt | 325 | 0 | 0 |
| Empty-wall negative after a tracked tilt | 325 | 0 | 0 |

On the second performer's sustained tilt (frames 250-299), the estimated eye midpoint landed inside the annotated face region on 27/50 upright frames and 49/50 with recovery. Across two paired runs, mean detector cost increased by 0.02-0.08 ms on the face recordings. On the final run, mean upright/recovery times were 3.118/3.194 ms for the first performer and 3.083/3.134 ms for the second. Corresponding p95 values were 4.086/4.152 and 4.000/4.071 ms. The benchmark alternates execution order on identical 320×240 frames, uses one OpenCV thread and excludes video decoding and frame resizing. These timings apply to this workstation. Recovery depends on having recently seen a face. The second performer tests another subject within the same recording setup.

### Camera and inference recovery

The workspace pose process publishes its neutral pane geometry while waiting for the configured camera. The packaged check starts the production stream with an unavailable DirectShow index, reads a complete pane, closes the host and checks the stream's exit code. A separate test injects a cold-open timeout followed by malformed frames and verifies that tracking resumes on the same camera index. The first-run provisioning preflight and standalone camera probe still require a working camera. [Packaged pose check](../../release/check_pose_stream.py) · [Camera reconnect tests](../../prototypes/webcam/test_camera_presence.py)

A hand inference or model-loading error clears the current gesture and schedules a fresh detector. Retry starts at one second, doubles after each failure and caps at 30 seconds. A regression injects a failed inference and a failed reload, then verifies that the worker resumes publishing fresh results while gestures remain enabled. [Recovery regression](../../prototypes/webcam/test_hand_worker.py)

### Gesture recognition and false activation

The tracker found a hand on all 325 ASL frames. Across seven crop anchors per frame, the median distance from the upstream reference was 0.055 palm widths and p95 was 0.164. Of 119 visually labeled stable frames, 116 matched the expected VRM pose. The other 206 frames contain transitions or shapes without a scored label.

| Source frames, inclusive | Expected shape | Matched | Other output |
|---|---|---:|---|
| 0–8 | Closed | 9/9 | — |
| 16–46 | Neutral, multiple extended digits | 30/31 | 1 point |
| 56–80 | Neutral, little finger extended | 25/25 | — |
| 135–161 | Point, index extended | 27/27 | — |
| 264–290 | Closed | 25/27 | 2 neutral |

The 134.6-second first head recording supplies a continuous no-command negative. Of 1,615 frames the hand detector emitted 1,593 lost, 12 neutral and **10 spurious open** poses across seven runs. The longest run was three frames. Neither default pointing nor placing every inferred point over the test app produced an engagement, resize or move.

With the default uncalibrated 0.70 m, 16:9 aim mapping, the 13-second signing clip produced zero engagements, resizes and moves. A second pass deliberately placed every inferred point over the app to test dwell and cancellation under favorable aiming conditions. Before the fix the engaged pointer appeared at frames 136 and 205. The latter came from a two-frame point after sustained neutral had hidden the pointer but retained the app selection. Sustained neutral now clears selection, and a new point must dwell again. Only frame 136 engaged after the fix. Neither pass resized or moved the app. Brief intermediate poses still preserve the existing selection.

These recordings cover two face performers and one signing hand. They establish neither a population false-activation rate nor accuracy for personal pointing calibration, intended pinch-drag-drop, open-palm resizing or USB reconnection. The reducer replay delivers each published sample at its source timestamp and does not measure live desktop polling, inference latency under load or camera frame drops.

### Scripted manipulation with recorded images

A separate 133-frame sequence at 25 Hz combines the TensorFlow signing clip with the open-palm photograph in the same Apache-2.0 test directory. It uses signing frames 135–157 to point and 266–289 for the fist. The script mirrors, scales and positions the palm photograph to match the hand at the cut. It holds signing frame 125 for the pinch, shifts the image right by 26% of its width over 20 frames, then cuts back to the recorded point for release. The fixture supplies an affine pointing calibration. Acquisition timing, calibration, cuts, palm hold and lateral travel are scripted. The production detector and hand worker infer the pose, hand identity and coordinates from each image. The C# reducer receives the mapped samples and posts its move request to a message-only Windows host. [Fixture sources](https://github.com/tensorflow/tfjs-models/tree/c731b9ebbd6f4c9e8bf99b0df76bbdbf9c25b07f/hand-pose-detection/test_data)

On November 30 the detector classified 22 of 24 recorded fist frames as closed. Two isolated neutral classifications interrupted the 420 ms dwell. The initial replay selected and moved the app, but recorded zero scale changes. During an established resize dwell the reducer now allows one uncertain frame when the gap between positive samples is at most 100 ms, and excludes the whole gap from dwell time. The same images selected the center app at frame 8, shrank it to half scale at frame 38, restored full scale at frame 58, and posted exactly one move to the right zone at frame 128. The original uninterrupted recordings retained their previous activation counts. Separate reducer checks cover consecutive uncertain frames, delayed reacquisition and insufficient positive dwell. This sequence exercises command delivery with deliberately constructed motion. Live success rates for a user making those gestures remain unmeasured.
