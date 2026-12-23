"""Camera-tracked desktop VR proof using sample panels."""

import argparse
import errno
from functools import lru_cache
import math
from pathlib import Path
import sys
import threading
import time

import cv2
import numpy as np
import win32event

from camera_presence import CameraPresence
from camera_capture import CameraCapture


TITLE = "VRM - Webcam preview"
VIEW_WIDTH, VIEW_HEIGHT = 1280, 720
MODEL = Path(__file__).resolve().parents[2] / "bin/webcam/face_detection_yunet_2023mar.onnx"
NEUTRAL = np.array([0.0, 0.0, 0.83])
RECENTER = (1014, 23, 132, 36)
EXIT = (1158, 23, 94, 36)


class OrbitSmoother:
    """Follow a sustained viewer position, ignoring small shifts around it."""
    def __init__(self):
        self.average = NEUTRAL.copy()
        self.goal = NEUTRAL.copy()
        self.position = NEUTRAL.copy()
        self.published = self.position.copy()

    def update(self, target, elapsed):
        # Limit catch-up after a stalled camera. All distances are in meters.
        dt = min(max(elapsed, 0.), .075)
        self.average += -math.expm1(-dt / .12) * (target - self.average)
        delta = self.average - self.goal
        distance = math.sqrt(float(delta @ delta))
        if distance > .012:
            self.goal += delta * (1 - .012 / distance)
        self.position += -math.expm1(-dt / .23) * (self.goal - self.position)
        step = self.position - self.published
        if step @ step >= .0004 ** 2:
            # Consumers use identity to skip stationary frames. Published poses are immutable.
            self.published = self.position.copy()
        return self.published


class FaceSampler:
    """Track a recently seen face through a roll, using one YuNet pass per frame."""
    turns = tuple(cv2.getRotationMatrix2D((160, 120), angle, 1) for angle in (45, -45))

    def __init__(self, detector):
        self.detector = detector
        self.orientation = 0
        self.last_seen = None
        self.rotated = np.empty((240, 320, 3), dtype=np.uint8)

    def sample(self, frame, now):
        recent = self.last_seen is not None and now - self.last_seen <= .45
        if not recent:
            self.orientation = 0
        transform = None
        if self.orientation:
            transform = self.turns[self.orientation - 1]
            frame = cv2.warpAffine(frame, transform, (320, 240), dst=self.rotated)
        _, faces = self.detector.detect(frame)
        if faces is None or len(faces) == 0:
            if recent:
                self.orientation = (self.orientation + 1) % 3
            return None
        self.last_seen = now
        face = max(faces, key=lambda candidate: candidate[2] * candidate[3])
        eye = (face[4:6] + face[6:8]) * .5
        mouth = (face[10:12] + face[12:14]) * .5
        # Turning left or right narrows the detection box even at a fixed distance.
        # The eye-to-mouth span is less sensitive to yaw and stays invariant under roll.
        span = max(4., float(np.linalg.norm(eye - mouth)))
        if transform is not None:
            inverse = cv2.invertAffineTransform(transform)
            eye = inverse[:, :2] @ eye + inverse[:, 2]
        return np.array([*eye, span])


def eye_translation(sample, neutral_face, mirrored):
    # Back-project both eye midpoints from the 320x240 detector image at their
    # own distances. Pixel offsets alone change on a straight lean whenever
    # the calibrated eyes are above, below, or to one side of the lens.
    depth = np.clip(NEUTRAL[2] * neutral_face[2] / sample[2], .50, 1.20)
    center = (159.5, 119.5)
    xy = ((sample[:2] - center) * depth - (neutral_face[:2] - center) * NEUTRAL[2]) / 240
    xy[0] *= 1 if mirrored else -1
    return np.array([np.clip(xy[0], -.26, .26), np.clip(xy[1], -.18, .18), depth])


class HeadTracker:
    def __init__(self, camera_index, model, mirrored, hands=None, *, wait_for_camera=False, start_idle=False):
        self.camera_index = camera_index
        self.mirrored = mirrored
        self.hands = hands
        self.camera_mode = "idle" if start_idle else "tracking"
        self.mode_changed = threading.Condition()
        self.stop = threading.Event()
        self.recenter = threading.Event()
        self.pose_changed = win32event.CreateEvent(None, False, False, None)
        self.latest = (NEUTRAL, "Looking for a face")
        self.presence = CameraPresence()
        self.tracked_at = 0.0
        self.frames = 0
        self.detections = 0
        self.worker = threading.Thread(target=self.track, daemon=True)
        # The workspace can render its neutral pose while the camera starts or reconnects.
        self.camera = None if wait_for_camera else self._open_camera()
        if self.camera is None:
            if not wait_for_camera:
                raise RuntimeError(f"Camera {camera_index} could not be opened. Close any app using it and retry.")
            self.latest = (NEUTRAL, f"Connecting to camera {camera_index}")
        try:
            self.detector = cv2.FaceDetectorYN.create(str(model), "", (320, 240), 0.82, 0.3, 32)
            self.worker.start()
        except BaseException:
            if self.camera is not None:
                self.camera.release()
            raise

    def _open_camera(self):
        started = time.monotonic()
        camera = CameraCapture(self.camera_index, self.stop)
        camera.small = self.hands is None
        if camera.opened:
            print(f"Camera {self.camera_index} opened in {time.monotonic() - started:.2f}s.",
                  file=sys.stderr, flush=True)
            return camera
        camera.release()
        return None

    def set_camera_mode(self, mode):
        with self.mode_changed:
            if self.camera_mode != mode:
                self.camera_mode = mode
                self.mode_changed.notify_all()

    def _frames(self):
        failures = 0
        retry_delay = .25
        while not self.stop.is_set():
            if self.camera_mode == "idle":
                if self.camera is not None:
                    self.camera.release()
                    self.camera = None
                if self.hands is not None:
                    self.hands.clear_frame()
                self.latest = (self.latest[0], "Camera paused")
                self.presence.update(None, time.monotonic())
                failures, retry_delay = 0, .25
                with self.mode_changed:
                    self.mode_changed.wait_for(lambda: self.camera_mode != "idle" or self.stop.is_set())
                continue
            if self.camera is None:
                if self.stop.wait(retry_delay):
                    break
                if self.camera_mode == "idle":
                    continue
                retry_delay = min(4., retry_delay * 2)
                try:
                    self.camera = self._open_camera()
                except (cv2.error, OSError) as error:
                    if not self.stop.is_set():
                        print(f"Camera {self.camera_index} open failed: {error}", file=sys.stderr, flush=True)
                    continue
                if self.camera is None:
                    continue
                failures = 0
            try:
                received, frame = self.camera.read()
            except (TimeoutError, BrokenPipeError, InterruptedError):
                # An outstanding read can no longer be used. Reap its owner before retry.
                failures = 5
                received = False
            except (cv2.error, OSError):
                received = False
            if (received and isinstance(frame, np.ndarray) and frame.dtype == np.uint8 and
                    frame.ndim == 3 and frame.shape[2] == 3 and frame.size):
                if failures or retry_delay > .25:
                    self.latest = (self.latest[0], "Looking for a face")
                failures = 0
                retry_delay = .25
                yield frame
                if self.camera_mode == "presence":
                    with self.mode_changed:
                        self.mode_changed.wait_for(lambda: self.camera_mode != "presence" or self.stop.is_set(), .15)
                continue
            failures += 1
            self.presence.update(None, time.monotonic())
            if failures < 5:
                self.latest = (self.latest[0], "Waiting for camera frames")
                if self.stop.wait(.1):
                    break
            else:
                self.latest = (self.latest[0], f"Reconnecting camera {self.camera_index}")
                self.camera.release()
                self.camera = None
                if self.hands is not None:
                    self.hands.clear_frame()

    def track(self):
        sampler = FaceSampler(self.detector)
        calibrating = []
        neutral_face = None
        smoother = OrbitSmoother()
        eye = smoother.published
        last_face = None
        next_presence = 0.
        last_update = time.monotonic()
        small = np.empty((240, 320, 3), dtype=np.uint8)
        try:
            for frame in self._frames():
                self.frames += 1
                if self.hands is not None:
                    self.hands.offer(frame)
                now = time.monotonic()
                if self.recenter.is_set():
                    self.recenter.clear()
                    neutral_face = None
                    calibrating.clear()

                mode = self.camera_mode
                if mode in ("idle", "hands") or (mode == "hands_presence" and now < next_presence):
                    continue
                if frame.shape != small.shape:
                    cv2.resize(frame, (320, 240), dst=small, interpolation=cv2.INTER_AREA)
                sample = sampler.sample(frame if frame.shape == small.shape else small, now)
                face_seen = sample is not None
                self.presence.update(face_seen, now)
                if mode != "tracking":
                    next_presence = now + .15
                    continue
                if face_seen:
                    self.detections += 1
                    if calibrating and now - last_face > .45:
                        calibrating.clear()
                    last_face = now
                    previous_eye = eye
                    if neutral_face is None:
                        calibrating.append(sample)
                        if len(calibrating) >= 10:
                            neutral_face = np.median(calibrating, axis=0)
                            calibrating.clear()
                            smoother = OrbitSmoother()
                            eye = smoother.published
                        self.latest = (eye, "Calibrating - face the screen")
                    else:
                        target = eye_translation(sample, neutral_face, self.mirrored)
                        eye = smoother.update(target, now - last_update)
                        self.tracked_at = now
                        self.latest = (eye, "Tracking")
                    if eye is not previous_eye:
                        win32event.SetEvent(self.pose_changed)
                elif last_face is not None and now - last_face > 0.45:
                    self.latest = (eye, "Face out of view - holding position")

                last_update = now
        except (cv2.error, OSError) as error:
            self.latest = (eye, "Camera error - close and reopen the preview")
            print(f"Camera error: {error}", file=__import__("sys").stderr, flush=True)
        finally:
            if self.camera is not None:
                self.camera.release()
            win32event.SetEvent(self.pose_changed)

    def close(self):
        with self.mode_changed:
            self.stop.set()
            self.mode_changed.notify_all()
        self.worker.join(timeout=2)


def project(points, screen_width):
    """Use a fixed projection so a pane pivot stays pinned while its normal tracks the viewer."""
    eye = NEUTRAL
    fraction = eye[2] / (eye[2] - points[:, 2:3])
    physical = eye[:2] + fraction * (points[:, :2] - eye[:2])
    return (physical * (VIEW_WIDTH / screen_width) + [VIEW_WIDTH / 2, VIEW_HEIGHT / 2]).astype(np.float32)


@lru_cache(maxsize=64)
def _local_corners(width, height, yaw, pitch, roll):
    """Pane offsets in its viewer-facing coordinate system, shared across poses."""
    right, down, normal = np.eye(3)
    if yaw or pitch or roll:
        a, b, c = np.radians([yaw, pitch, roll])
        right, normal = right*np.cos(a)-normal*np.sin(a), right*np.sin(a)+normal*np.cos(a)
        down = down*np.cos(b)+normal*np.sin(b)
        right, down = right*np.cos(c)+down*np.sin(c), down*np.cos(c)-right*np.sin(c)
    right *= width * .5
    down *= height * .5
    return np.array([-right - down, right - down, right + down, down - right])


def corners(center, width, height, eye, yaw=0, pitch=0, roll=0):
    """Orient the virtual screen toward the viewer and return its four world corners."""
    direction = eye - center
    nx, ny, nz = direction / np.linalg.norm(direction)
    horizontal = math.hypot(nx, nz)
    rx, rz = nz / horizontal, -nx / horizontal
    basis = np.array([(rx, 0, rz), (ny * rz, horizontal, -ny * rx), (nx, ny, nz)])
    return _local_corners(width, height, yaw, pitch, roll) @ basis + center


def label(image, value, point, size=0.55, color=(207, 214, 219), thickness=1):
    cv2.putText(image, value, point, cv2.FONT_HERSHEY_SIMPLEX, size, color, thickness, cv2.LINE_AA)


def make_panel(name, subtitle, width, height, accent):
    image = np.full((height, width, 3), (31, 32, 34), dtype=np.uint8)
    cv2.rectangle(image, (0, 0), (width - 1, height - 1), (111, 115, 119), 2)
    cv2.line(image, (24, 82), (width - 24, 82), accent, 2, cv2.LINE_AA)
    label(image, name, (24, 44), 1.02, (245, 245, 246), 2)
    label(image, subtitle, (24, 69), 0.50)
    for y in range(113, height - 18, 25):
        cv2.line(image, (25, y), (width - 25, y), (62, 66, 69), 1, cv2.LINE_AA)
    for x in range(25, width - 24, 32):
        cv2.line(image, (x, 111), (x, height - 19), (50, 54, 56), 1, cv2.LINE_AA)
    return image


def image_corners(width, height):
    return np.array([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]], dtype=np.float32)


def screen_to_panel(point, transform, size):
    source = cv2.perspectiveTransform(np.array([[point]], dtype=np.float64), transform)[0, 0]
    x, y = map(round, source)
    return (x, y) if 0 <= x < size[0] and 0 <= y < size[1] else None


def paint_panel(output, image, quad):
    x, y, w, h = cv2.boundingRect(quad)
    left, top = max(0, x), max(0, y)
    right, bottom = min(VIEW_WIDTH, x + w), min(VIEW_HEIGHT, y + h)
    if left >= right or top >= bottom:
        return
    target = (quad - np.array([left, top], dtype=np.float32)).astype(np.float32)
    height, width = image.shape[:2]
    transform = cv2.getPerspectiveTransform(image_corners(width, height), target)
    warped = cv2.warpPerspective(image, transform, (right - left, bottom - top))
    mask = np.zeros(warped.shape[:2], dtype=np.uint8)
    cv2.fillConvexPoly(mask, np.rint(target).astype(np.int32), 255)
    cv2.copyTo(warped, mask, output[top:bottom, left:right])


def inside(point, box):
    x, y, w, h = box
    return x <= point[0] < x + w and y <= point[1] < y + h


def scene_panels():
    center = (np.array([0., 0., -.16]), .365, .205)
    sides = [
        (np.array([-.305, -.003, -.245]), .218, .123, make_panel("Docs", "Sample panel", 440, 248, (148, 177, 156))),
        (np.array([.305, -.003, -.245]), .218, .123, make_panel("Chat", "Sample panel", 440, 248, (165, 157, 198))),
    ]
    sample = make_panel("Workspace", "Sample center panel", 640, 360, (172, 191, 215))
    return center, sides, sample


def preview(tracker, screen_width, fullscreen):
    center, sides, sample = scene_panels()
    frame = np.empty((VIEW_HEIGHT, VIEW_WIDTH, 3), dtype=np.uint8)
    import tkinter as tk
    from PIL import Image, ImageTk

    root = tk.Tk()
    root.title(TITLE)
    root.configure(background="#0d0c0b")
    if fullscreen:
        root.attributes("-fullscreen", True)
    else:
        root.geometry(f"{VIEW_WIDTH}x{VIEW_HEIGHT}")
    canvas = tk.Canvas(root, highlightthickness=0, background="#0d0c0b")
    canvas.pack(fill="both", expand=True)
    canvas_image = canvas.create_image(0, 0, anchor="nw")
    photo = None
    viewport = (0, 0, VIEW_WIDTH, VIEW_HEIGHT)

    def on_mouse(event):
        x, y, width, height = viewport
        point = ((event.x - x) * VIEW_WIDTH / width, (event.y - y) * VIEW_HEIGHT / height)
        if inside(point, RECENTER):
            tracker.recenter.set()
        elif inside(point, EXIT):
            root.destroy()

    def redraw():
        nonlocal photo, viewport
        start = time.monotonic()
        eye, status = tracker.latest
        frame[:] = (11, 12, 13)
        for position, width, height, texture in sides:
            quad = project(corners(position, width, height, eye), screen_width)
            paint_panel(frame, texture, quad)
        quad = project(corners(*center, eye), screen_width)
        paint_panel(frame, sample, quad)

        label(frame, status, (34, 45), .65, (197, 211, 196), 1)
        label(frame, "Move your head left, right, up, or closer.", (34, VIEW_HEIGHT - 31), .52)
        for box, caption in ((RECENTER, "Recenter"), (EXIT, "Exit")):
            x, y, w, h = box
            cv2.rectangle(frame, (x, y), (x + w, y + h), (46, 48, 51), -1)
            label(frame, caption, (x + 15, y + 24))

        cw, ch = canvas.winfo_width(), canvas.winfo_height()
        scale = min(cw / VIEW_WIDTH, ch / VIEW_HEIGHT)
        width, height = max(1, round(VIEW_WIDTH * scale)), max(1, round(VIEW_HEIGHT * scale))
        x, y = (cw - width) // 2, (ch - height) // 2
        viewport = (x, y, width, height)
        rgb = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
        if rgb.size != (width, height):
            rgb = rgb.resize((width, height), Image.Resampling.BILINEAR)
        first_frame = photo is None
        photo = ImageTk.PhotoImage(rgb)
        canvas.coords(canvas_image, x, y)
        canvas.itemconfigure(canvas_image, image=photo)
        if first_frame:
            print("Webcam preview rendered its first frame.", flush=True)
        root.after(max(1, round((1 / 45 - (time.monotonic() - start)) * 1000)), redraw)

    canvas.bind("<ButtonRelease-1>", on_mouse)
    root.bind("<Escape>", lambda _: root.destroy())
    root.after_idle(redraw)
    root.mainloop()


def orbit_eye(pane, eye):
    horizontal = pane.get("orbit_horizontal", True)
    vertical = pane.get("orbit_vertical", True)
    if horizontal and vertical:
        return eye
    if not horizontal and not vertical:
        return NEUTRAL
    return np.where((horizontal, vertical, True), eye, NEUTRAL)


def frame_dimensions(role, pane, screen_width):
    import monitor_settings as ms
    aspect = ms.aspects(pane)[1]
    scale = pane["scale"] / 100
    if "frame_diagonal" in pane:
        h = pane["frame_diagonal"] * scale / math.hypot(1, aspect)
        return h * aspect * pane.get("frame_aspect_factor", 1), h
    basis = pane.get("frame_basis", role)
    long_edge = (ms.PLACEMENT[basis][3] if basis in ms.PLACEMENT else .16 * screen_width) * scale
    return long_edge * min(1, aspect), long_edge / max(1, aspect)


def pane_world(role, p, screen_width, eye, *, manual=False, shift=None):
    import monitor_settings as ms
    width, height = frame_dimensions(role, p, screen_width)
    role = p.get("frame_basis", role)
    if role in ms.PLACEMENT:
        px,py,pz,_ = ms.PLACEMENT[role]
    else:
        row, column = divmod(ms.EXTRA_ROLES.index(role), 3)
        px = (0, -.23, .23)[column] * screen_width
        py = (-.22, .22)[row] * screen_width
        pz = -.16
    pivot = np.array([px,py,pz], dtype=float)
    pivot[2] += p.get("depth", 0) / 100
    depth_factor = (NEUTRAL[2] - pivot[2]) / NEUTRAL[2]
    pivot[0] += p["x"] / 100 * screen_width * depth_factor
    pivot[1] += p["y"] / 100 * screen_width * VIEW_HEIGHT / VIEW_WIDTH * depth_factor
    if manual:
        if shift is not None:
            pivot += shift
        return corners(pivot, width, height, eye, roll=p["roll"])
    # Track relative to a forward-facing monitor. Its lateral placement must
    # never introduce an implicit yaw or pitch.
    tracking_eye = orbit_eye(p, eye) + np.array([pivot[0], pivot[1], 0.])
    world = corners(pivot, width, height, tracking_eye, p["yaw"], p["pitch"], p["roll"])
    return world


CURVE_SEGMENTS = 32
FLAT_U = np.array([0, 0, 1, 1], dtype="<f4")
CURVED_U = np.repeat(np.linspace(0, 1, CURVE_SEGMENTS + 1, dtype="<f4"), 2)


def _strip_indices(columns):
    # Outlines run across the top and back along the bottom. Alternate bottom
    # and top at each column to form a clockwise triangle strip.
    top = np.arange(columns)
    return np.column_stack((2 * columns - 1 - top, top)).ravel()


FLAT_STRIP = _strip_indices(2)
CURVED_STRIP = _strip_indices(CURVE_SEGMENTS + 1)


def surface_columns(outline):
    """Return paired top and bottom vertices from left to right."""
    count = len(outline) // 2
    return np.stack((outline[:count], outline[count:][::-1]), axis=1)


def surface_midpoint(outline):
    if len(outline) == 4:
        return outline.mean(axis=0, keepdims=True)
    columns = surface_columns(outline)
    return columns[len(columns) // 2].mean(axis=0, keepdims=True)


@lru_cache(maxsize=64)
def _unit_curve(degrees):
    """Offsets along the chord axis and normal for a unit arc length."""
    half_angle = np.radians(degrees) / 2
    angles = np.linspace(-half_angle, half_angle, CURVE_SEGMENTS + 1)[:, None]
    return np.sin(angles) / (2 * half_angle), np.sin(angles / 2) ** 2 / half_angle


def curved_surface(quad, degrees, *, hinge_column=None):
    if degrees < 1e-6:
        return quad
    right = quad[1] - quad[0]
    down = quad[3] - quad[0]
    rx, ry, rz = right
    dx, dy, dz = down
    normal = np.array([ry * dz - rz * dy, rz * dx - rx * dz, rx * dy - ry * dx])
    normal *= math.hypot(rx, ry, rz) / np.linalg.norm(normal)
    along, depth = _unit_curve(degrees)
    top = (quad[0] + quad[1]) * .5 + along * right + depth * normal
    if hinge_column is not None:
        top += quad[:2][hinge_column] - top[hinge_column]
    return np.concatenate((top, (top + down)[::-1]))


def _tracked_surfaces(panes, screen_width, eye):
    """Return each surface's outline, starting at its upper-left corner."""
    import monitor_settings as ms
    hinged = panes.get("Center", {}).get("hinged_sides", False)
    result = {
        role: curved_surface(pane_world(role, pane, screen_width, eye), pane.get("curvature", 0))
        for role, pane in panes.items() if not ms.hinged_side(panes, role)
    }
    if not hinged:
        return result
    center = result["Center"]
    edges = surface_columns(center)[[0, -1]]
    down = edges[0, 1] - edges[0, 0]
    down /= np.linalg.norm(down)
    for role, sign in (("Left", -1), ("Right", 1)):
        if role not in panes or not ms.hinged_side(panes, role):
            continue
        pane = panes[role]
        width, height = frame_dimensions(role, pane, screen_width)
        degrees = pane.get("curvature", 0)
        hinge = edges[0 if sign < 0 else 1].mean(axis=0)
        toward = orbit_eye(pane, eye) - hinge
        toward -= down * np.dot(toward, down)
        distance = np.linalg.norm(toward)
        if distance < 1e-9:
            right = edges[1, 0] - edges[0, 0]
            right /= np.linalg.norm(right)
        else:
            toward /= distance
            # The midpoint's tangent is parallel to the chord. Aim it using the
            # actual lateral distance from the hinge to the midpoint.
            chord = width * np.sinc(degrees / 360)
            along = np.clip(sign * chord / (2 * distance), -1, 1)
            right = along * toward + np.sqrt(1 - along**2) * np.cross(down, toward)
        outer = hinge + sign * width * right
        left, right_edge = (outer, hinge) if sign < 0 else (hinge, outer)
        half = down * (height / 2)
        quad = np.array([left-half, right_edge-half, right_edge+half, left+half])
        result[role] = curved_surface(quad, degrees, hinge_column=-1 if sign < 0 else 0)
    return result


class BoundedWorkspace:
    """Limit head-driven rotation in the same view frustum used by project()."""
    def __init__(self, panes, screen_width):
        self.panes = panes
        captured = panes.get("Center", {}).get("static_eye")
        self.static_eye = np.asarray(captured) if captured is not None else None
        self.manual = self.static_eye is not None and panes.get("Center", {}).get("manual_eye", False)
        self.width = screen_width
        self.neutral = _tracked_surfaces(panes, screen_width, NEUTRAL)
        if panes.get("Center", {}).get("hinged_sides"):
            group = placement_group(panes, "Center")
            self.groups = [group, *((role,) for role in self.neutral if role not in group)]
        else:
            self.groups = [(role,) for role in self.neutral]
        # One preview pixel of guard space also covers float32 clip-space rounding.
        self.slope = NEUTRAL[2] / (screen_width * (np.array([VIEW_WIDTH, VIEW_HEIGHT]) / 2 - 1) / VIEW_WIDTH)
        self.shifts = []
        self.retreat = []
        for roles in self.groups:
            points = np.concatenate([self.neutral[r] for r in roles])
            # Intersect the legal translations of every vertex. Only a surface
            # wider or taller than the entire output needs depth compensation.
            radius = (NEUTRAL[2] - points[:, 2, None]) / self.slope
            low = (-radius - points[:, :2]).max(axis=0)
            high = (radius - points[:, :2]).min(axis=0)
            retreat = max(0., float(np.max((low-high) * self.slope / 2)))
            shift = np.clip(np.zeros(2), low-retreat/self.slope, high+retreat/self.slope)
            self.shifts.append(np.array([*shift, -retreat]))
            self.retreat.append(retreat)

    def overflow(self, geometry, roles, shift=0):
        points = np.concatenate([geometry[role] for role in roles]) + shift
        required = np.max(np.abs(points[:, :2]) * self.slope, axis=1)
        return np.max(required + points[:, 2] - NEUTRAL[2])

    def at(self, eye):
        if self.static_eye is not None:
            eye = self.static_eye
        if self.manual:
            result = {}
            for role, pane in self.panes.items():
                shift = np.zeros(3)
                shift[2] = min(0., eye[2] - .05 - pane_world(role, pane, self.width, NEUTRAL).mean(axis=0)[2])
                for _ in range(32):
                    outline = curved_surface(pane_world(role, pane, self.width, eye, manual=True, shift=shift),
                                             pane.get("curvature", 0))
                    excess = self.overflow({role: outline}, (role,))
                    if excess <= 1e-9:
                        break
                    shift[2] -= excess + .001
                result[role] = outline
            return result
        desired = self.neutral if np.array_equal(eye, NEUTRAL) else _tracked_surfaces(self.panes, self.width, eye)
        result = {}
        for roles, shift in zip(self.groups, self.shifts):
            safe = desired
            if desired is not self.neutral and self.overflow(desired, roles, shift) > 1e-12:
                safe = self.neutral
                low, high = 0., 1.
                group_panes = {role: self.panes[role] for role in roles}
                for _ in range(12):
                    mid = (low + high) / 2
                    candidate = _tracked_surfaces(group_panes, self.width, NEUTRAL + (eye - NEUTRAL) * mid)
                    if self.overflow(candidate, roles, shift) <= 1e-12:
                        safe, low = candidate, mid
                    else:
                        high = mid
            for role in roles:
                result[role] = safe[role] + shift
        return result


def placement_group(panes, role):
    from monitor_settings import hinged_side
    if role == "Center" or hinged_side(panes, role):
        return tuple(r for r in ("Center", "Left", "Right") if r in panes and (r == "Center" or hinged_side(panes, r)))
    return (role,)


def workspace_world(panes, screen_width, eye):
    return BoundedWorkspace(panes, screen_width).at(eye)


def diagonal_inches(outline, display, viewport):
    # Average both corner-to-corner distances so a tilted frame has one readout.
    quad = outline[[0, len(outline)//2-1, len(outline)//2, -1]]
    diagonals = (quad[:2] - quad[2:]) * (display.width_mm, display.height_mm) / viewport
    return float(np.linalg.norm(diagonals, axis=1).mean() / 25.4)


def diagonal_unit(panes, role, screen_width, display):
    """World length of one face-on inch at zero depth offset."""
    import monitor_settings as ms
    anchor = placement_group(panes, role)[0]
    pane = panes[anchor]
    basis = pane.get("frame_basis", anchor)
    depth = ms.PLACEMENT.get(basis, (0, 0, -.16, 0))[2]
    return float(25.4 / display.height_mm * screen_width * VIEW_HEIGHT / VIEW_WIDTH *
                 (NEUTRAL[2] - depth) / NEUTRAL[2])


def sync_frame_sizes(panes, screen_width, display):
    for role, pane in panes.items():
        if "diagonal_inches" in pane:
            set_frame_geometry(pane, panes, role, screen_width, display)


def set_frame_geometry(pane, panes, role, screen_width, display):
    pane["frame_aspect_factor"] = (display.height_mm / VIEW_HEIGHT) / (display.width_mm / VIEW_WIDTH)
    pane["frame_diagonal"] = pane["diagonal_inches"] * diagonal_unit(panes, role, screen_width, display)


def size_pane_inches(panes, role, screen_width, eye, display, inches):
    """Set the face-on diagonal, independent of placement and tracking pose."""
    pane = dict(panes[role], scale=100, diagonal_inches=inches)
    set_frame_geometry(pane, panes, role, screen_width, display)
    return pane


def smart_align(panes, screen_width, eye):
    """Dock projected frames to nearby neighbors and keep the arrangement on screen."""
    span = np.array([VIEW_WIDTH, VIEW_HEIGHT])
    gap = 4.0  # Preview pixels at the canonical projection size.
    eye = np.asarray(panes["Center"].get("static_eye") or eye)

    def bounds(surface):
        points = project(surface, screen_width)
        return np.array([points.min(axis=0), points.max(axis=0)], dtype=float)

    def dock_delta(box, neighbor, axis, side, fraction):
        cross = 1 - axis
        delta = np.empty(2)
        delta[axis] = neighbor[side, axis] - box[1-side, axis] + (gap if side else -gap)
        edges = neighbor[:, cross] - box[:, cross]
        delta[cross] = edges[0] + fraction * (edges[1] - edges[0])
        return delta

    boxes = {role: bounds(q) for role, q in workspace_world(panes, screen_width, eye).items()}
    group = placement_group(panes, "Center")
    placed = {r: boxes[r] for r in group}
    pending = [r for r in panes if r not in group]
    docks = {}

    def overlaps(box, other):
        return np.all(np.minimum(box[1], other[1]) - np.maximum(box[0], other[0]) > .5)

    while pending:
        choices = []
        near = np.min([b[0] for b in placed.values()], axis=0)
        far = np.max([b[1] for b in placed.values()], axis=0)
        for role in pending:
            for parent, neighbor in placed.items():
                for axis in (0, 1):
                    for side in (0, 1):
                        for fraction in (.5, 0., 1.):
                            delta = dock_delta(boxes[role], neighbor, axis, side, fraction)
                            box = boxes[role] + delta
                            extent = np.maximum(far, box[1]) - np.minimum(near, box[0])
                            if (extent <= span - 2 + .001).all() and not any(overlaps(box, b) for b in placed.values()):
                                travel = delta / span
                                choices.append((np.dot(travel, travel), role, parent, axis, side, fraction))
        if not choices:
            raise ValueError("These frames could not fit together. Reduce a frame’s size or change the rough layout.")
        _, role, parent, axis, side, fraction = min(choices, key=lambda choice: choice[0])
        docks[role] = parent, axis, side, fraction
        placed[role] = boxes[role] + dock_delta(boxes[role], placed[parent], axis, side, fraction)
        pending.remove(role)

    # Translate the plan just enough to fit. In particular, two large frames
    # can sit side by side even when neither fits beside the original Center.
    draft = {r: dict(panes[r]) for r in panes}
    anchor = boxes["Center"].mean(axis=0)
    for _ in range(8):
        near = np.min([b[0] for b in placed.values()], axis=0)
        far = np.max([b[1] for b in placed.values()], axis=0)
        anchor += np.maximum(0, 1-near) + np.minimum(0, span-1-far)
        for role in ("Center", *docks):
            members = group if role == "Center" else (role,)
            pane = draft[role]
            for _ in range(16):
                surfaces = workspace_world({r: draft[r] for r in members}, screen_width, eye)
                placed.update({r: bounds(q) for r, q in surfaces.items()})
                if role == "Center":
                    delta = anchor - placed[role].mean(axis=0)
                else:
                    parent, axis, side, fraction = docks[role]
                    delta = dock_delta(placed[role], placed[parent], axis, side, fraction)
                if np.max(np.abs(delta)) < .25:
                    break
                pane["x"], pane["y"] = map(float, np.clip(
                    np.array([pane["x"], pane["y"]]) + 100 * delta / span, -100, 100))
            else:
                break
        else:
            if all((b[0] >= -.5).all() and (b[1] <= span+.5).all() for b in placed.values()):
                if not any(overlaps(placed[r], placed[s]) for r in docks for s in placed if r != s):
                    return {r: (draft[r]["x"], draft[r]["y"]) for r in ("Center", *docks)}
                break
    raise ValueError("These frames could not align at their current sizes and angles. Adjust the rough layout and try again.")


def projected_overlap(first, second):
    """Test convex quads, allowing edges to touch."""
    edges = np.concatenate((np.roll(first, -1, axis=0) - first,
                            np.roll(second, -1, axis=0) - second))
    lengths = np.linalg.norm(edges, axis=1)
    nonzero = lengths > 0
    axes = edges[nonzero][:, [1, 0]] * (-1, 1) / lengths[nonzero, None]
    a, b = first @ axes.T, second @ axes.T
    shared = np.minimum(a.max(axis=0), b.max(axis=0)) - np.maximum(a.min(axis=0), b.min(axis=0))
    return bool(np.all(shared > .0002))


def surface_overlap(first, second):
    if len(first) == len(second) == 4:
        return projected_overlap(first, second)
    def strips(outline):
        columns = surface_columns(outline)
        return np.stack((columns[:-1, 0], columns[1:, 0], columns[1:, 1], columns[:-1, 1]), axis=1)
    a, b = strips(first), strips(second)
    shared = np.minimum(a.max(axis=1)[:, None], b.max(axis=1)) - np.maximum(a.min(axis=1)[:, None], b.min(axis=1))
    rows, columns = np.nonzero(np.all(shared > .0002, axis=2))
    return any(projected_overlap(a[i], b[j]) for i, j in zip(rows, columns))


def best_pane_scale(panes, role, visible_roles, screen_width, eye):
    from itertools import combinations
    from monitor_settings import MIN_SCALE, MAX_SCALE

    visible_roles = tuple(visible_roles)
    # A wider hinged center also moves the side panes.
    affected = placement_group(panes, role) if role == "Center" else (role,)
    pairs = [(a, b) for a, b in combinations(visible_roles, 2) if a in affected or b in affected]
    group = placement_group(panes, role)
    candidate = {r: panes[r] for r in group}
    candidate[role] = dict(panes[role])
    poses = (NEUTRAL,) if np.array_equal(eye, NEUTRAL) else (NEUTRAL, eye)
    captured = panes.get("Center", {}).get("static_eye")
    if captured is not None:
        poses = (np.asarray(captured),)
    fixed = {r: p for r, p in panes.items() if r not in group}
    fixed_workspace = BoundedWorkspace(fixed, screen_width) if fixed else None
    neighbors = [
        {r: project(q, screen_width) for r, q in fixed_workspace.at(pose).items()}
        if fixed_workspace else {} for pose in poses
    ]

    def fits(scale):
        candidate[role]["scale"] = scale
        workspace = BoundedWorkspace(candidate, screen_width)
        # A depth retreat would hide an oversized frame's overflow and move its pivot.
        if workspace.overflow(workspace.neutral, affected) > 0:
            return False
        for pose, fixed_projection in zip(poses, neighbors):
            projected = {**fixed_projection, **{r: project(q, screen_width) for r, q in workspace.at(pose).items()}}
            if cv2.contourArea(projected[role]) < .5:
                return False
            if any(surface_overlap(projected[a], projected[b]) for a, b in pairs):
                return False
        return True

    # Hinges and the tracking limits can move projected edges as the scale changes.
    # Scan down from the cap, then refine the highest fit to hundredths of a percent.
    for scale in range(MAX_SCALE, MIN_SCALE - 1, -1):
        if fits(scale):
            low, high = scale * 100, min((scale + 1) * 100, MAX_SCALE * 100 + 1)
            while high - low > 1:
                mid = (low + high) // 2
                if fits(mid / 100):
                    low = mid
                else:
                    high = mid
            return low / 100
    return None


def pose_vertices(outline, screen_width, fit, vertices=None):
    # Match PaneScaler's fixed packet stride. Flat surfaces use only two columns.
    world = outline[FLAT_STRIP if len(outline) == 4 else CURVED_STRIP]
    if vertices is None:
        vertices = np.empty((2 * (CURVE_SEGMENTS + 1), 5), dtype="<f4")
    active = vertices[:len(world)]
    # Send clip coordinates directly. The GPU divides X and Y by W during projection.
    scale = 2 * NEUTRAL[2] / screen_width
    active[:, 0] = world[:, 0] * scale
    active[:, 1] = world[:, 1] * (-scale * VIEW_WIDTH / VIEW_HEIGHT)
    active[:, 2] = fit
    active[:, 3] = NEUTRAL[2] - world[:, 2]
    active[:, 4] = FLAT_U if len(world) == 4 else CURVED_U
    vertices[len(world):] = 0
    return vertices


def stream_pose(tracker, screen_width, bridge=None):
    import sys
    import monitor_settings as ms
    previous = None
    import json
    import os
    initial = os.environ.get("VRM_START_LAYOUT")
    settings = json.loads(initial) if initial else ms.defaults()
    roles = tuple(os.environ.get("VRM_ACTIVE_ROLES", ",".join(ms.ROLES)).split(","))
    packet = np.empty((len(roles), 2 * (CURVE_SEGMENTS + 1), 5), dtype="<f4")
    settings = {role: settings[role] for role in roles}
    next_check = 0
    desktop_aspect = float(os.environ.get("VRM_DESKTOP_ZONE_ASPECT", 0))
    fixed_home = os.environ.get("VRM_FIXED_HOME_ZONE") or None
    main_role = fixed_home
    version = int(os.environ["VRM_START_LAYOUT_STAMP"]) if initial else None
    draft = None
    draft_version = 0
    frozen_eye = None
    reported_eye = None
    reported_stamp = None
    reported_presence = None
    workspace = None
    # The regular workspace negotiates a four-float trailer with its projector.
    # Standalone pose consumers retain the original vertex-only format.
    scene_packet = np.zeros(4, dtype="<f4") if os.environ.get("VRM_SCENE_POSE") == "1" else None
    scene_width = screen_width
    display = None
    if output := os.environ.get("VRM_SCENE_OUTPUT"):
        from physical_display import detect
        # The estimated width is only used when the monitor has no EDID.
        display = detect(output, (0, 0, VIEW_WIDTH, VIEW_HEIGHT), screen_width)
    calibration_path = ms.PATH.with_name("screen-calibration.json")
    calibration_stamp = None
    wallpaper_path = ms.PATH.with_name("live-wallpaper.json")
    wallpaper_stamp = None
    tide_vault = False
    previous_viewer = None
    signals = [bridge.recenter, bridge.changed, tracker.pose_changed] if bridge else [tracker.pose_changed]
    host = None
    if os.environ.get("VRM_POSE_HOST_PID"):
        import win32api
        import win32con
        host = win32api.OpenProcess(win32con.SYNCHRONIZE, False, int(os.environ["VRM_POSE_HOST_PID"]))
    while tracker.worker.is_alive() and (host is None or win32event.WaitForSingleObject(host, 0) != 0):
        if bridge and bridge.version != draft_version:
            draft_version, draft = bridge.read()
            frozen_eye = np.array(draft["eye"]) if draft else None
            previous = None
            next_check = 0
        if time.monotonic() >= next_check:
            next_check = time.monotonic() + .4
            if scene_packet is not None:
                try:
                    stamp = wallpaper_path.stat().st_mtime_ns
                except FileNotFoundError:
                    stamp = 0
                if stamp != wallpaper_stamp:
                    selection = ms.load_preference(wallpaper_path, {})
                    tide_vault = isinstance(selection, dict) and selection.get("scene") == "tide-vault"
                    wallpaper_stamp = stamp
            if display is not None:
                try:
                    stamp = calibration_path.stat().st_mtime_ns
                except FileNotFoundError:
                    stamp = 0
                if stamp != calibration_stamp:
                    calibrated = display.with_saved_calibration(ms.load_preference(calibration_path, {}))
                    scene_width = calibrated.width_mm / 1000
                    calibration_stamp = stamp
                    workspace = previous = previous_viewer = None
            if desktop_aspect and not fixed_home:
                chosen = ms.load_preference(ms.PATH.with_name("window-main-zone.json"), "Center")
                chosen = chosen if chosen in roles else "Center"
                if chosen != main_role:
                    main_role = chosen
                    previous = None
            profile = Path(os.environ.get("VRM_POSE_PROFILE", ms.PATH))
            stamp = profile.stat().st_mtime_ns if profile.exists() else 0
            if stamp != version:
                saved = ms.load(profile)
                settings = {role: saved.get(role, settings[role]) for role in roles}
                version = stamp
                previous = None
        panes = draft["panes"] if draft else settings
        mode = "tracking"
        if panes.get("Center", {}).get("manual_eye") or (panes.get("Center", {}).get("static_eye") is not None and not draft and not tide_vault):
            hands = bridge and bridge.hand_enabled()
            presence_needed = bridge and bridge.presence_enabled()
            if hands:
                mode = "hands_presence" if presence_needed else "hands"
            else:
                mode = "presence" if presence_needed else "idle"
        tracker.set_camera_mode(mode)
        eye, status = tracker.latest
        viewer = (frozen_eye if draft else eye) if tide_vault else None
        if bridge:
            presence = tracker.presence.at(time.monotonic())
            if presence != reported_presence:
                bridge.publish_presence(presence)
                reported_presence = presence
        stamp = tracker.tracked_at if mode == "tracking" and status == "Tracking" else 0.
        if bridge and (eye is not reported_eye or stamp != reported_stamp):
            bridge.publish_eye(eye, stamp)
            reported_eye, reported_stamp = eye, stamp
        if workspace is None or workspace.panes is not panes:
            if display is not None and draft is None:
                sync_frame_sizes(panes, screen_width, calibrated)
            workspace = BoundedWorkspace(panes, screen_width)
        if tide_vault and workspace.manual:
            viewer = workspace.static_eye
        if workspace.static_eye is not None:
            eye = workspace.static_eye
        elif draft:
            eye = frozen_eye
        geometry_changed = eye is not previous
        if geometry_changed:
            geometry = workspace.at(eye)
            for index, role in enumerate(roles):
                p = panes[role]
                desktop, aspect = ms.aspects(p)
                if draft: desktop = draft["sources"][role]
                if role == main_role:
                    desktop = desktop_aspect
                pose_vertices(geometry[role], screen_width, desktop/aspect, packet[index])
        if geometry_changed or viewer is not previous_viewer:
            try:
                sys.stdout.buffer.write(memoryview(packet).cast("B"))
                if scene_packet is not None:
                    scene_packet[:] = (*viewer, scene_width) if viewer is not None else 0
                    sys.stdout.buffer.write(memoryview(scene_packet).cast("B"))
                sys.stdout.buffer.flush()
            except OSError as error:
                # Windows CRT can report EINVAL when the projector closes its pipe.
                import stat
                fd = sys.stdout.fileno()
                if error.errno not in (errno.EPIPE, errno.EINVAL) or not stat.S_ISFIFO(os.fstat(fd).st_mode):
                    raise
                with open(os.devnull, "wb") as sink:
                    os.dup2(sink.fileno(), fd)
                return
            previous = eye
            previous_viewer = viewer
        # Wake for pose changes, editor drags, or recenter requests. Check settings periodically.
        signal = win32event.WaitForMultipleObjects(signals, False, max(1, round((next_check - time.monotonic()) * 1000)))
        if bridge and signal == win32event.WAIT_OBJECT_0:
            tracker.recenter.set()


def main():
    import os
    from contextlib import ExitStack

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--camera", type=int, default=0, help="Windows DirectShow video device index")
    parser.add_argument("--screen-width", type=float, default=0.70, help="Physical screen width in meters")
    parser.add_argument("--model", type=Path, default=MODEL)
    parser.add_argument("--windowed", action="store_true")
    parser.add_argument("--live-app", action="store_true", help="Capture the interactive Windows test app in the center")
    parser.add_argument("--mirrored-camera", action="store_true")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--stream-pose", action="store_true")
    group.add_argument("--desktops", nargs=4, metavar=("LEFT", "CENTER", "RIGHT", "OUTPUT"))
    group.add_argument("--windows", nargs=3, type=int, metavar=("LEFT", "CENTER", "RIGHT"))
    group.add_argument("--pick-windows", action="store_true")
    parser.add_argument("--probe", type=float, help="Test the camera for this many seconds without a window")
    args = parser.parse_args()
    if args.screen_width <= 0 or (args.probe is not None and args.probe <= 0):
        parser.error("Screen width and probe duration must be positive.")
    if not args.model.is_file():
        parser.error(f"YuNet model missing at {args.model}. Run Start-VrmWebcam.ps1 to download it.")
    cv2.setNumThreads(2)
    selected = args.windows
    if args.pick_windows:
        from live_window import choose_windows
        selected = choose_windows()
        if not selected:
            return 0
    if args.desktops:
        import ctypes
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    with ExitStack() as cleanup:
        bridge = hands = None
        channel = os.environ.get("VRM_LAYOUT_PREVIEW") if args.stream_pose else None
        if channel:
            from layout_preview import LayoutPreview
            bridge = LayoutPreview(channel)
            cleanup.callback(bridge.close)
            if os.environ.get("VRM_WINDOW_HANDS") == "1":
                from hand_gestures import HandWorker
                hands = HandWorker(bridge, args.mirrored_camera)
                cleanup.callback(hands.close)
        tracker = HeadTracker(args.camera, args.model, args.mirrored_camera, hands,
                              wait_for_camera=args.stream_pose, start_idle=args.stream_pose)
        cleanup.callback(tracker.close)
        if args.probe is not None:
            time.sleep(args.probe)
            eye, state = tracker.latest
            print(f"{tracker.frames} camera frames, {tracker.detections} face detections; {state}.")
            return 0 if tracker.frames else 1
        if args.stream_pose:
            stream_pose(tracker, args.screen_width, bridge)
        elif args.desktops:
            from live_window import LiveMonitor
            with ExitStack() as sources_cleanup:
                sources = []
                for device in args.desktops[:3]:
                    source = LiveMonitor(device)
                    sources_cleanup.callback(source.close)
                    sources.append(source)
                from gl_preview import run
                run(tracker, args.screen_width, True, sources[1], (sources[0], sources[2]), args.desktops[3])
        elif selected:
            from live_window import LiveWindow
            with ExitStack() as sources_cleanup:
                sources = []
                for hwnd in selected:
                    source = LiveWindow(hwnd)
                    sources_cleanup.callback(source.close)
                    sources.append(source)
                from gl_preview import run
                run(tracker, args.screen_width, not args.windowed, sources[1], (sources[0], sources[2]))
        elif args.live_app:
            from live_window import LiveWindow
            live = LiveWindow()
            try:
                from gl_preview import run
                run(tracker, args.screen_width, not args.windowed, live)
            finally:
                live.close()
        else:
            preview(tracker, args.screen_width, not args.windowed)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
