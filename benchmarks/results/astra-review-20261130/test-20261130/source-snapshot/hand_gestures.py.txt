"""Local palm and hand landmark inference for Window mode."""
import hashlib
import math
from pathlib import Path
import sys
import threading
import time
from urllib.request import urlopen

import cv2
import numpy as np

MODEL_ROOT = Path(__file__).resolve().parents[2] / "bin/webcam"
MODEL_REV = "48b10fa505aeb51fbd127fc60a5c660040e823b7"
MODELS = {
    "palm_detection_mediapipe_2023feb.onnx": "78ff51c38496b7fc8b8ebdb6cc8c1abb02fa6c38427c6848254cdaba57fcce7c",
    "handpose_estimation_mediapipe_2023feb.onnx": "db0898ae717b76b075d9bf563af315b29562e11f8df5027a1ef07b02bef6d81c",
}

OFF, LOADING, READY, UNAVAILABLE = range(4)
LOST, POINT, PINCH, CLOSED, OPEN, NEUTRAL = range(6)
UNKNOWN_HAND, LEFT_HAND, RIGHT_HAND = range(3)
AIM_TARGETS = ((.12, .15), (.88, .15), (.88, .85), (.12, .85), (.50, .50))
NORMALIZED_BYTES = np.arange(256, dtype=np.float32) / 255


def model_url(name):
    directory = name.split("_2023feb")[0]
    return f"https://media.githubusercontent.com/media/opencv/opencv_zoo/{MODEL_REV}/models/{directory}/{name}"


def model_file(name, expected, root):
    path = root / name
    if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == expected:
        return path
    # Installed copies ship with the models. Source checkouts fetch them on first use.
    with urlopen(model_url(name), timeout=10) as stream:
        data = stream.read(5_000_001)
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"Checksum mismatch for {name}")
    root.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".download")
    temporary.write_bytes(data)
    temporary.replace(path)
    return path


def hand_pose(points):
    """Classify in 3D so the same pose works with either hand at different angles."""
    palm = (np.linalg.norm(points[0] - points[9]) + np.linalg.norm(points[5] - points[17])) / 2
    if not np.isfinite(points).all() or palm < 1e-5:
        return LOST
    bases = points[[5, 9, 13, 17]]
    tips = points[[8, 12, 16, 20]]
    # Compare reach to the length of each finger. This detects a straight
    # finger even when the fingertip points toward the camera.
    joints = points[5:].reshape(4, 4, 3)
    lengths = np.linalg.norm(np.diff(joints, axis=1), axis=2).sum(axis=1)
    reach = np.linalg.norm(tips - bases, axis=1)
    straight = reach > lengths * .85
    gap = np.linalg.norm(points[4] - points[8]) / palm
    if gap < .32 and not straight[1:].any():
        return PINCH if straight[0] or np.linalg.norm(points[8] - points[5]) > palm * .55 else CLOSED
    if reach[0] > lengths[0] * .77 and not (reach[1:] > lengths[1:] * .88).any() and gap > .36:
        return POINT
    if straight.all() and gap > .65:
        return OPEN
    if not straight.any() and np.linalg.norm(points[4] - points[5]) < palm * .65:
        return CLOSED
    return NEUTRAL


def pointing_ray(world, pixels, width, height):
    """Intersect a camera-space index finger ray with the plane through the camera."""
    # MediaPipe supplies metric, hand-relative points. Recover their translation
    # with the pinhole projection X + tx = image_x * (Z + tz), likewise for Y.
    focal = width / (2 * math.tan(math.radians(35)))
    xy = (pixels - (width / 2, height / 2)) / focal
    count = len(world)
    axes = np.tile(np.eye(2), (count, 1))
    coefficients = np.column_stack((axes, -xy.ravel()))
    offsets = (xy * world[:, 2, None] - world[:, :2]).ravel()
    translation = np.linalg.lstsq(coefficients, offsets, rcond=None)[0]
    if not np.isfinite(translation).all():
        return None
    if not .10 < translation[2] < 2.5:
        # A nearly head-on pointing pose can make the depth fit ill-conditioned.
        # Estimate distance from the palm width and place it on its camera ray.
        palm_width = np.linalg.norm(world[5] - world[17])
        image_width = np.linalg.norm(xy[5] - xy[17])
        depth = np.clip(palm_width / max(image_width, .025), .15, 2.0)
        palm = np.array([*(xy[[0, 5, 9, 17]].mean(axis=0) * depth), depth])
        translation = palm - world[[0, 5, 9, 17]].mean(axis=0)
    hand = world + translation
    finger = hand[5:9]
    # Average the base and fingertip segments to reduce single-joint jitter.
    direction = finger[2:].mean(axis=0) - finger[:2].mean(axis=0)
    length = np.linalg.norm(direction)
    if length < .005:
        return None
    origin = finger[2:].mean(axis=0)
    # Bound the extrapolation when the webcam cannot resolve a shallow depth
    # component. The user's calibration accounts for this compressed range.
    depth_step = min(direction[2], -.30 * length)
    hit = origin[:2] - origin[2] / depth_step * direction[:2]
    return tuple(hit) if np.isfinite(hit).all() else None


def calibration_point(points):
    """Find the center of the densest majority of a target's ray estimates."""
    if len(points) < 4:
        return None
    rays = np.asarray(points)
    distances = np.linalg.norm(rays[:, None] - rays[None, :], axis=2)
    majority = len(rays) // 2 + 1
    nearest = np.argpartition(distances, majority - 1, axis=1)[:, :majority]
    spread = np.take_along_axis(distances, nearest, axis=1).max(axis=1)
    return np.median(rays[nearest[spread.argmin()]], axis=0)


class AimFitError(ValueError):
    def __init__(self, target=None):
        super().__init__("The targets did not give distinct directions. Point at each cross from your normal seat.")
        self.target = target


def fit_aim(samples):
    """Fit screen coordinates to the measured intersections at the five targets."""
    measured = np.column_stack((np.asarray(samples), np.ones(len(AIM_TARGETS))))
    targets = np.asarray(AIM_TARGETS)
    def fit(rows):
        matrix = np.linalg.lstsq(measured[rows], targets[rows], rcond=None)[0]
        error = np.linalg.norm(measured @ matrix - targets, axis=1)
        return matrix, error

    all_rows = np.arange(len(targets))
    matrix, errors = fit(all_rows)
    if np.linalg.cond(measured) <= 80 and errors.max() <= .19:
        return matrix.tolist()
    # Keep the other four measurements if they agree on which target was off.
    candidates = []
    for index in all_rows:
        remaining = all_rows[all_rows != index]
        if np.linalg.cond(measured[remaining]) <= 80:
            _, errors = fit(remaining)
            if errors[remaining].max() <= .13 and errors[index] >= .24:
                candidates.append((float(errors[remaining].mean()), int(index)))
    raise AimFitError(min(candidates)[1] if candidates else None)


def map_aim(x, y, calibration, screen_width, aspect):
    if calibration is None:
        return .5 + x / screen_width, y * aspect / screen_width
    horizontal, vertical, offset = calibration
    return (x * horizontal[0] + y * vertical[0] + offset[0],
            x * horizontal[1] + y * vertical[1] + offset[1])


class HandLandmarks:
    """Run the OpenCV Zoo MediaPipe models using their NHWC inputs."""
    def __init__(self, root=MODEL_ROOT):
        palm, hand = (model_file(name, checksum, root) for name, checksum in MODELS.items())
        self.palm = cv2.dnn.readNet(str(palm))
        self.hand = cv2.dnn.readNet(str(hand))
        self.anchors = np.concatenate([np.repeat(
            (np.indices((size, size))[[1, 0]].reshape(2, -1).T + .5) * (192 / size),
            count, axis=0) for size, count in ((24, 2), (12, 6))])
        self.previous = None
        self.landmarks = None
        self.tracked_frames = 0
        self.side = UNKNOWN_HAND
        self.side_score = None

    @staticmethod
    def infer(net, frame):
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        normalized = cv2.LUT(rgb, NORMALIZED_BYTES) if rgb.dtype == np.uint8 else rgb.astype(np.float32) / 255
        net.setInput(normalized[None])
        return net.forward(net.getUnconnectedOutLayersNames())

    def reset(self):
        self.previous = self.landmarks = None
        self.tracked_frames = 0
        self.side = UNKNOWN_HAND
        self.side_score = None

    def find_palm(self, frame):
        height, width = frame.shape[:2]
        scale = 192 / max(width, height)
        pad = np.array([(192 - width * scale) / 2, (192 - height * scale) / 2])
        letterbox = cv2.warpAffine(frame, np.column_stack((np.eye(2) * scale, pad)), (192, 192))
        boxes, scores = self.infer(self.palm, letterbox)
        candidates = np.flatnonzero(scores[0, :, 0] >= .6)  # About 65% confidence.
        if not len(candidates):
            return None
        centers = (boxes[0, candidates, :2] + self.anchors[candidates] - pad) / scale
        if self.previous is not None:
            close = np.linalg.norm(centers - self.previous, axis=1) < max(width, height) * .18
            if not close.any():
                return None
            candidates, centers = candidates[close], centers[close]
        best = np.argmax(scores[0, candidates, 0])
        anchor = candidates[best]
        return (boxes[0, anchor, 4:].reshape(7, 2) + self.anchors[anchor] - pad) / scale

    def estimate(self, frame, landmarks, threshold):
        wrist, middle = landmarks[[0, 2]]
        axis = middle - wrist
        angle = math.degrees(math.atan2(axis[0], -axis[1]))
        transform = cv2.getRotationMatrix2D((0, 0), angle, 1.)
        rotated = landmarks @ transform[:, :2].T
        lo, hi = rotated.min(axis=0), rotated.max(axis=0)
        side = max(hi - lo) * 3
        if side < 24 or not np.isfinite(side):
            return None
        crop_center = (lo + hi) / 2 - [0, .4 * (hi[1] - lo[1])]
        transform *= 224 / side
        transform[:, 2] = 112 - crop_center * (224 / side)
        crop = cv2.warpAffine(frame, transform, (224, 224))
        screen, confidence, handedness, world = self.infer(self.hand, crop)
        if confidence.item() < threshold or not np.isfinite(screen).all() or not np.isfinite(world).all():
            return None
        inverse = cv2.invertAffineTransform(transform)
        pixels = screen.reshape(21, 3)[:, :2] @ inverse[:, :2].T + inverse[:, 2]
        world = world.reshape(21, 3)
        world[:, :2] = world[:, :2] @ (inverse[:, :2] * (224 / side)).T
        return world, pixels, handedness.item()

    def track(self, frame, mirrored):
        # Follow the previous knuckles between palm detections. An index finger
        # pointed toward the lens can obscure the palm in a single frame.
        estimate = None
        if self.landmarks is not None and self.tracked_frames < 12:
            estimate = self.estimate(frame, self.landmarks, .64)
        if estimate is None:
            landmarks = self.find_palm(frame)
            if landmarks is not None:
                estimate = self.estimate(frame, landmarks, .77)
                if estimate is not None:
                    self.tracked_frames = 0
            if estimate is None and self.landmarks is not None and self.tracked_frames >= 12:
                estimate = self.estimate(frame, self.landmarks, .64)
                self.tracked_frames = 8
        if estimate is None:
            return LOST, 0., 0., UNKNOWN_HAND, None
        world, pixels, handedness = estimate
        score = 1 - handedness if mirrored else handedness
        self.side_score = score if self.side_score is None else .8 * self.side_score + .2 * score
        if self.side == UNKNOWN_HAND or not .25 <= self.side_score <= .75:
            self.side = RIGHT_HAND if self.side_score >= .5 else LEFT_HAND
        self.landmarks = pixels[[0, 5, 9, 13, 17, 1, 2]]
        self.previous = self.landmarks.mean(axis=0)
        self.tracked_frames += 1
        gesture = hand_pose(world)
        height, width = frame.shape[:2]
        finger = world[5:9]
        joints = np.linalg.norm(np.diff(finger, axis=0), axis=1).sum()
        reach = np.linalg.norm(finger[-1] - finger[0])
        aim = None
        # Calibration already receives explicit intent from Space. Accept a
        # partially curled index finger and any position of the other fingers.
        if reach > max(.022, .60 * joints):
            hit = pointing_ray(world, pixels, width, height)
            if hit is not None:
                x, y = hit
                aim = (float(x if mirrored else -x), float(y))
        if gesture == POINT and aim is not None:
            return POINT, *aim, self.side, aim
        # A pinched finger has no reliable ray. Use relative fingertip travel
        # from the point at which the app was grabbed.
        x, y = pixels[8] / (width, height)
        if not mirrored:
            x = 1 - x
        return (NEUTRAL if gesture == POINT else gesture,
                float(np.clip((x - .12) / .76, 0, 1)), float(np.clip((y - .17) / .66, 0, 1)), self.side, aim)


class HandWorker:
    """Share the existing webcam stream and keep inference off the face-tracking thread."""
    INITIAL_RETRY = 1.
    MAX_RETRY = 30.

    def __init__(self, bridge, mirrored):
        self.bridge, self.mirrored = bridge, mirrored
        self.frame = None
        self.frame_lock = threading.Lock()
        self.generation = 0
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.worker = threading.Thread(target=self.run, daemon=True)
        self.worker.start()

    def offer(self, frame):
        if self.bridge.hand_enabled():
            with self.frame_lock:
                self.frame = (time.monotonic(), frame)
            self.wake.set()
        else:
            self.clear_frame()

    def clear_frame(self):
        with self.frame_lock:
            if self.frame is None:
                return
            self.frame = None
            self.generation += 1
        self.wake.set()

    def run(self):
        detector = None
        last = 0.
        seen = 0.
        retry_at = 0.
        retry_delay = self.INITIAL_RETRY
        generation = self.generation
        while not self.stop.is_set():
            self.wake.wait(.25)
            self.wake.clear()
            with self.frame_lock:
                sample = self.frame
                current_generation = self.generation
            if generation != current_generation:
                if detector is not None:
                    detector.reset()
                generation = current_generation
                seen = 0.
            if sample is None:
                if detector:
                    detector.reset()
                if last or retry_at:
                    self.publish(OFF)
                retry_at = 0.
                retry_delay = self.INITIAL_RETRY
                last = 0.
                seen = 0.
                continue
            stamp, frame = sample
            if stamp == last or stamp < retry_at:
                continue
            last = stamp
            try:
                if detector is None:
                    self.publish(LOADING)
                    detector = HandLandmarks()
                    continue
                if time.monotonic() - stamp < .25:
                    pose = detector.track(frame, self.mirrored)
                    retry_at = 0.
                    retry_delay = self.INITIAL_RETRY
                    if pose[0] != LOST:
                        seen = stamp
                    elif stamp - seen < .24:
                        continue
                    else:
                        detector.reset()
                    # A disconnect/disable can invalidate an in-flight inference.
                    # Newer frames alone do not invalidate it: that would starve a
                    # detector running more slowly than the camera.
                    with self.frame_lock:
                        if generation == self.generation and time.monotonic() - stamp < .25:
                            self.publish(READY, *pose, stamp=stamp)
            except (cv2.error, OSError, ValueError) as error:
                print(f"Hand tracking unavailable: {error}", file=sys.stderr, flush=True)
                self.publish(UNAVAILABLE)
                detector = None
                seen = 0.
                retry_at = time.monotonic() + retry_delay
                retry_delay = min(retry_delay * 2, self.MAX_RETRY)

    def publish(self, status, gesture=LOST, x=0., y=0., side=UNKNOWN_HAND, aim=None, *, stamp=0.):
        if not self.stop.is_set():
            self.bridge.publish_hand(status, gesture, x, y, stamp, side, aim)

    def close(self):
        self.stop.set()
        self.wake.set()
        self.worker.join(timeout=.5)
