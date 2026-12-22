"""Replay licensed motion clips on the shipped trackers, with a deterministic frame clock."""
import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
from itertools import chain, groupby
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import urlopen

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
runtime = Path(os.environ.get("VRM_TEST_RUNTIME_ROOT", ROOT))
sys.path.insert(0, str(runtime / "prototypes/webcam"))
import hand_gestures
import preview
from camera_presence import AWAY, PRESENT
from hand_gestures import CLOSED, LOST, NEUTRAL, POINT, READY, HandLandmarks, HandWorker, map_aim
from preview import HeadTracker, MODEL

INTEL = "intel-iot-devkit/sample-videos/57978890822836f2b4743852f04f62fc511757e4"
TF = "tensorflow/tfjs-models/c731b9ebbd6f4c9e8bf99b0df76bbdbf9c25b07f/hand-pose-detection/test_data"
HEAD = "head-pose-face-detection-female.mp4"
SECOND_HEAD = "head-pose-face-detection-male.mp4"
HAND = "asl_hand.25fps.mp4"
OPEN_PHOTO = "hands.jpg"
REFERENCE = "asl_hand.full.json"
ASSETS = {
    HEAD: (INTEL, "e9290821ac0e0a186e8f5cae5e3b56e8062921642d46a5f65f1ca5b311811fc5"),
    SECOND_HEAD: (INTEL, "994ca625f091d1422b93d97a4bd67c4de1e5ed7064c9079a68cd7526c96bfd68"),
    HAND: (TF, "57c10fb1eb76639edf43e9675213dcc495c51851e32a3592cacaa9437be4f37e"),
    OPEN_PHOTO: (TF, "240c082e80128ff1ca8a83ce645e2ba4d8bc30f0967b7991cf5fa375bab489e1"),
    REFERENCE: (TF, "34f5abb7ff4d35e2ab631760d10d9c12f982596d0a24961445dc020de69d46b4"),
}
NAMES = ("lost", "point", "pinch", "closed", "open", "neutral")
# Inclusive, visually labeled stable intervals. Exclude ambiguous curls and transitions.
LABELS = [(0, 8, CLOSED), (16, 46, NEUTRAL), (56, 80, NEUTRAL), (135, 161, POINT),
          (264, 290, CLOSED)]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fixtures(directory):
    directory.mkdir(parents=True, exist_ok=True)
    for name, (source, digest) in ASSETS.items():
        path = directory / name
        if path.exists():
            require(sha256(path.read_bytes()).hexdigest() == digest, f"{name}: cache hash mismatch")
            continue
        with urlopen(f"https://raw.githubusercontent.com/{source}/{name}", timeout=45) as response:
            data = response.read(16_000_001)
        require(sha256(data).hexdigest() == digest, f"{name}: download hash mismatch")
        path.write_bytes(data)


def frames(path, start, stop, fps):
    cap = cv2.VideoCapture(str(path))
    try:
        require(cap.isOpened() and cap.get(cv2.CAP_PROP_FPS) == fps, f"{path.name}: unexpected frame rate")
        if start:
            require(cap.set(cv2.CAP_PROP_POS_FRAMES, start), f"{path.name}: seek failed")
        for frame_index in range(start, stop):
            ok, frame = cap.read()
            require(ok, f"{path.name}: missing frame {frame_index}")
            yield frame
    finally:
        cap.release()


def head_replay(directory):
    # Interrupted initial calibration, lateral tilts, second absence, and return.
    # The face-free frames are from the hand clip, presented at this replay's 12 Hz.
    sections = [(HEAD, 137, 144), (HAND, 0, 48), (HEAD, 0, 320), (HAND, 0, 132), (HEAD, 320, 352)]
    traces = []
    now = 1.

    def replay(tracker):
        nonlocal now
        for name, start, stop in sections:
            section = []
            traces.append(section)
            with closing(frames(directory / name, start, stop, 12 if name == HEAD else 25)) as source:
                for frame in source:
                    now = 1 + tracker.frames / 12
                    prior = tracker.detections
                    yield frame
                    eye, status = tracker.latest
                    section.append((eye.tolist(), status, tracker.presence.at(now), tracker.detections > prior))

    # Use production detector setup and track loop. Replace only acquisition, scheduling and clock.
    with (patch.object(HeadTracker, "_open_camera", return_value=SimpleNamespace(release=lambda: None)),
          patch.object(preview.threading.Thread, "start"), patch.object(HeadTracker, "_frames", replay),
          patch.object(preview, "time", SimpleNamespace(monotonic=lambda: now))):
        tracker = HeadTracker(0, MODEL, mirrored=False)
        tracker.track()
    require([len(t) for t in traces] == [stop - start for _, start, stop in sections], "Incomplete head replay")
    initial, interrupted, motion, absent, returned = traces
    tracking = next(i for i, row in enumerate(motion) if row[1] == "Tracking")
    left, right = (float(np.median([row[0][0] for row in motion[a:b]]))
                   for a, b in [(105, 135), (240, 265)])
    hold = next(i for i, row in enumerate(absent) if row[1].startswith("Face out of view"))
    away = next(i for i, row in enumerate(absent) if row[2] == AWAY)
    present = next(i for i, row in enumerate(returned) if row[2] == PRESENT)
    result = dict(initial_detections=sum(r[3] for r in initial), first_tracking_frame=tracking,
                  motion_detections=sum(r[3] for r in motion), visible_but_away=sum(r[2] == AWAY for r in motion),
                  left_tilt_x_m=round(left, 4),
                  right_tilt_x_m=round(right, 4), face_free_detections=sum(r[3] for r in interrupted + absent),
                  hold_frame=hold, away_frame=away, return_tracking=returned[0][1], present_frame=present)
    print("Head", json.dumps(result), flush=True)
    require(result["face_free_detections"] == 0 and all(r[0] == motion[-1][0] for r in absent),
            "Face-free interval changed held pose or detected a face")
    require(result["initial_detections"] == 7, "Invalid interrupted calibration setup")
    require(left > .025 and right < -.025, "Signed tilt response missing")
    require(all(row[2] != AWAY for row in motion[6:]), "Visible tilted face triggered an away transition")
    require(all(row[2] != AWAY for row in interrupted), "Brief face loss triggered auto-hide")
    require(hold == 5 and away == 120 and present == 6 and returned[0][1] == "Tracking",
            "Unexpected loss/reacquisition timing")
    require(tracking == 10, "Interrupted calibration reused samples from before face loss")


def compare_roll(directory):
    # Compare on identical decoded frames. Alternate execution order to reduce timing bias.
    def network():
        return cv2.FaceDetectorYN.create(str(MODEL), "", (320, 240), .82, .3, 32)

    upright = network()
    roll_detector = network()
    for name, count, fps in [(HEAD, 1615, 12), (SECOND_HEAD, 1604, 12), (HAND, 325, 25), ("wall", 325, 12)]:
        sampler = preview.FaceSampler(roll_detector)
        # Give the negative recordings a recently tracked, rolled face to lose.
        if name in (HAND, "wall"):
            for i, frame in enumerate(frames(directory / HEAD, 64, 105, 12)):
                warmup = cv2.resize(frame, (320, 240), interpolation=cv2.INTER_AREA)
                sample = sampler.sample(warmup, (i - 41) / 12)
            require(sample is not None and sampler.orientation, "Negative replay must begin after a rolled face")
        detections = [0, 0]
        tilted = [0, 0]
        times = [[], []]
        source = directory / (HEAD if name == "wall" else name)
        for i, frame in enumerate(frames(source, 0, count, fps)):
            if name == "wall":
                frame = frame[:, :frame.shape[1] // 8]
            small = cv2.resize(frame, (320, 240), interpolation=cv2.INTER_AREA)
            for mode in ((0, 1) if i % 2 else (1, 0)):
                start = time.perf_counter_ns()
                if mode:
                    sample = sampler.sample(small, i / fps)
                    seen = sample is not None
                else:
                    _, faces = upright.detect(small)
                    seen = faces is not None and len(faces) > 0
                times[mode].append((time.perf_counter_ns() - start) / 1e6)
                detections[mode] += seen
                if seen and name == SECOND_HEAD and 250 <= i < 300:
                    if mode:
                        x, y = sample[:2]
                    else:
                        face = max(faces, key=lambda row: row[2] * row[3])
                        x, y = (face[4:6] + face[6:8]) * .5
                    # Visual annotation in the native 320x240 input, around the tilted face.
                    tilted[mode] += int(178 <= x <= 235 and 60 <= y <= 115)
        quantiles = np.round(np.percentile(times, [50, 95], axis=1).T, 3)
        print(name, "upright / roll detections", detections, "p50/p95 ms", quantiles.tolist(),
              "mean ms", np.round(np.mean(times, axis=1), 3).tolist(), flush=True)
        if name in (HEAD, SECOND_HEAD):
            require(detections[1] > detections[0], f"No face coverage improvement on {name}")
            if name == SECOND_HEAD:
                print("Held-out tilt, frames 250..299: eye midpoint inside face region", tilted, flush=True)
                require(tilted[1] > tilted[0], "No held-out tilt improvement inside the annotated face region")
        else:
            require(detections == [0, 0], f"Spurious face on {name}")


def scripted_manipulation(directory):
    # Splice genuine frames, then translate a held pinch in image space. No pose labels are injected.
    yield from frames(directory / HAND, 135, 158, 25)
    yield from frames(directory / HAND, 266, 290, 25)
    palm = cv2.flip(cv2.imread(str(directory / OPEN_PHOTO)), 1)
    # Align the palm center and scale to the signing hand at the cut.
    palm = cv2.warpAffine(palm, np.float32([[1.3, 0, -376], [0, 1.3, 230]]),
                          (620, 1080), borderMode=cv2.BORDER_REPLICATE)
    yield from (palm for _ in range(23))
    yield from frames(directory / HAND, 135, 158, 25)
    pinch, = frames(directory / HAND, 125, 126, 25)
    yield from (pinch for _ in range(12))
    height, width = pinch.shape[:2]
    for dx in np.linspace(0, .26 * width, 20):
        yield cv2.warpAffine(pinch, np.float32([[1, 0, dx], [0, 1, 0]]),
                             (width, height), borderMode=cv2.BORDER_REPLICATE)
    yield from frames(directory / HAND, 135, 143, 25)


def hands_replay(directory, trace_path):
    reference = np.asarray(json.loads((directory / REFERENCE).read_text()))
    require(reference.shape == (325, 21, 3), "Unexpected landmark reference shape")
    stream = []
    for name, length, fps in [(HEAD, 1615, 12), (HAND, 325, 25), ("scripted-manipulation", 133, 25)]:
        scripted = name == "scripted-manipulation"
        detector = HandLandmarks()
        poses, errors = [], []
        before = len(stream)
        now = 0.
        index = -1

        def track(frame, mirrored):
            sample = detector.track(frame, mirrored)
            poses.append(sample[0])
            if name == HAND and sample[0] != LOST:
                # Normalize error of the tracker's seven crop anchors by reference palm width.
                truth = reference[index, :, :2]
                anchors = truth[[0, 5, 9, 13, 17, 1, 2]]
                errors.extend(np.linalg.norm(detector.landmarks - anchors, axis=1)
                              / np.linalg.norm(truth[5] - truth[17]))
            return sample

        def publish(status, gesture, x, y, stamp, side, aim):
            if status == READY:
                if gesture == POINT:
                    # Fixture calibration places the signing clip's pointing ray over the center app.
                    calibration = [[1, 0], [0, 1], [.55, 1.12]] if scripted else None
                    x, y = map_aim(x, y, calibration, .70, 16 / 9)
                stream.append(f"{name},{index},{fps},{gesture},{x},{y},{side}")

        bridge = SimpleNamespace(publish_hand=publish)
        with (patch.object(hand_gestures.threading.Thread, "start"),
              patch.object(hand_gestures, "time", SimpleNamespace(monotonic=lambda: now)),
              patch.object(hand_gestures, "HandLandmarks",
                           return_value=SimpleNamespace(track=track, reset=detector.reset)),
              closing(scripted_manipulation(directory) if scripted else frames(directory / name, 0, length, fps)) as video):
            worker = HandWorker(bridge, mirrored=True)
            # One bootstrap tick loads the networks, just as the live worker does.
            ticks = chain([(0.5, None)], ((1 + i / fps, f) for i, f in enumerate(video)))

            def next_tick(timeout):
                nonlocal now, index
                tick = next(ticks, None)
                if tick is None:
                    worker.stop.set()
                    return
                now, frame = tick
                worker.frame = (now, frame)
                if frame is not None:
                    index += 1

            worker.wake = SimpleNamespace(wait=next_tick, clear=lambda: None)
            worker.run()

        require(len(poses) == length, f"{name}: missing inference results")
        require(len(stream) > before, f"{name}: worker published no samples for the gesture reducer")
        counts = {NAMES[k]: v for k, v in sorted(Counter(poses).items())}
        print(name, counts, flush=True)
        if name == HEAD:
            for pose, group in groupby(enumerate(poses), key=lambda row: row[1]):
                interval = list(group)
                if pose not in (LOST, NEUTRAL):
                    print("Action pose", NAMES[pose], "frames", interval[0][0], "to", interval[-1][0])
        if name == HAND:
            require(poses.count(LOST) <= .05 * length, "Lost the hand in over 5% of the signing clip")
            quantiles = np.percentile(errors, [50, 95])
            print("Anchor error / palm width, p50 and p95", np.round(quantiles, 3))
            require(quantiles[1] < .25, "95th percentile anchor error exceeded a quarter palm width")
            for first, last, expected in LABELS:
                segment = poses[first:last + 1]
                print(first, last, NAMES[expected], {NAMES[k]: v for k, v in Counter(segment).items()})
                require(segment.count(expected) >= .8 * len(segment), f"Gesture regression at {first}..{last}")
    trace_path.write_text("\n".join(stream) + "\n", encoding="ascii")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path(tempfile.gettempdir()) / "vrm-temporal-qualification")
    args = parser.parse_args()
    fixtures(args.cache)
    require(sha256(MODEL.read_bytes()).hexdigest() ==
            "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4", "Unexpected YuNet model")
    cv2.setNumThreads(1)
    print("OpenCV", cv2.__version__, "NumPy", np.__version__, flush=True)
    head_replay(args.cache)
    compare_roll(args.cache)
    with tempfile.TemporaryDirectory() as scratch:
        trace = Path(scratch) / "poses.csv"
        hands_replay(args.cache, trace)
        subprocess.run(["dotnet", "run", "-c", "Release", "--project", str(ROOT / "benchmarks/gestures/GestureChecks.csproj"),
                        "--", "--replay", str(trace)], check=True)


if __name__ == "__main__":
    main()
