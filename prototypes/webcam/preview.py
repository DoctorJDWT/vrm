"""Camera-tracked desktop VR proof using sample panels."""

import argparse
from functools import lru_cache
import math
from pathlib import Path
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

    def sample(self, frame, now):
        recent = self.last_seen is not None and now - self.last_seen <= .45
        if not recent:
            self.orientation = 0
        transform = None
        if self.orientation:
            transform = self.turns[self.orientation - 1]
            frame = cv2.warpAffine(frame, transform, (320, 240))
        _, faces = self.detector.detect(frame)
        if faces is None or len(faces) == 0:
            if recent:
                self.orientation = (self.orientation + 1) % 3
            return None
        self.last_seen = now
        face = max(faces, key=lambda candidate: candidate[2] * candidate[3])
        eye = (face[4:6] + face[6:8]) * .5
        if transform is not None:
            inverse = cv2.invertAffineTransform(transform)
            eye = inverse[:, :2] @ eye + inverse[:, 2]
        return np.array([*eye, max(12, face[2])])


class HeadTracker:
    def __init__(self, camera_index, model, mirrored, hands=None, *, wait_for_camera=False):
        self.camera_index = camera_index
        self.mirrored = mirrored
        self.hands = hands
        self.stop = threading.Event()
        self.recenter = threading.Event()
        self.pose_changed = win32event.CreateEvent(None, False, False, None)
        self.latest = (NEUTRAL, "Looking for a face")
        self.presence = CameraPresence()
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
        camera = CameraCapture(self.camera_index, self.stop)
        if camera.opened:
            return camera
        camera.release()
        return None

    def _frames(self):
        failures = 0
        retry_delay = .25
        while not self.stop.is_set():
            if self.camera is None:
                if self.stop.wait(retry_delay):
                    break
                retry_delay = min(4., retry_delay * 2)
                try:
                    self.camera = self._open_camera()
                except (cv2.error, OSError):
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
        last_update = time.monotonic()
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

                small = cv2.resize(frame, (320, 240), interpolation=cv2.INTER_AREA)
                sample = sampler.sample(small, now)
                face_seen = sample is not None
                self.presence.update(face_seen, now)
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
                        # Approximate translation from apparent face size and camera image position.
                        # The C920 is facing the viewer, so its horizontal image axis is reversed.
                        depth = np.clip(NEUTRAL[2] * neutral_face[2] / sample[2], 0.50, 1.20)
                        xy = (sample[:2] - neutral_face[:2]) * depth / 240
                        xy[0] *= 1 if self.mirrored else -1
                        target = np.array([np.clip(xy[0], -.26, .26), np.clip(xy[1], -.18, .18), depth])
                        eye = smoother.update(target, now - last_update)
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
        self.stop.set()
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


def pane_world(role, p, screen_width, eye):
    import monitor_settings as ms
    if role in ms.PLACEMENT:
        px,py,pz,width = ms.PLACEMENT[role]
    else:
        row, column = divmod(ms.EXTRA_ROLES.index(role), 3)
        px = (0, -.23, .23)[column] * screen_width
        py = (-.22, .22)[row] * screen_width
        pz, width = -.16, .16 * screen_width
    pivot = np.array([px,py,pz], dtype=float)
    depth_factor = (NEUTRAL[2] - pivot[2]) / NEUTRAL[2]
    pivot[0] += p["x"] / 100 * screen_width * depth_factor
    pivot[1] += p["y"] / 100 * screen_width * VIEW_HEIGHT / VIEW_WIDTH * depth_factor
    _, aspect = ms.aspects(p)
    long_edge = width * p["scale"] / 100
    world = corners(pivot, long_edge*min(1,aspect), long_edge/max(1,aspect), orbit_eye(p, eye),
                    p["yaw"], p["pitch"], p["roll"])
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
        for role, pane in panes.items() if not (hinged and role in ("Left", "Right"))
    }
    if not hinged:
        return result
    center = result["Center"]
    edges = surface_columns(center)[[0, -1]]
    down = edges[0, 1] - edges[0, 0]
    down /= np.linalg.norm(down)
    for role, sign in (("Left", -1), ("Right", 1)):
        if role not in panes:
            continue
        pane = panes[role]
        _, aspect = ms.aspects(pane)
        size = ms.PLACEMENT[role][3] * pane["scale"] / 100
        width, height = size * min(1, aspect), size / max(1, aspect)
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
        self.width = screen_width
        self.neutral = _tracked_surfaces(panes, screen_width, NEUTRAL)
        if panes.get("Center", {}).get("hinged_sides"):
            self.groups = [tuple(role for role in self.neutral if role in ("Center", "Left", "Right"))]
            self.groups.extend((role,) for role in self.neutral if role not in ("Center", "Left", "Right"))
        else:
            self.groups = [(role,) for role in self.neutral]
        # One preview pixel of guard space also covers float32 clip-space rounding.
        self.slope = NEUTRAL[2] / (screen_width * (np.array([VIEW_WIDTH, VIEW_HEIGHT]) / 2 - 1) / VIEW_WIDTH)
        # Oversized saved layouts may already cross the border at rest. Give those
        # a fixed depth correction once, so a lean never changes pane size to fit.
        self.retreat = [max(0., self.overflow(self.neutral, group)) for group in self.groups]

    def overflow(self, geometry, roles):
        points = np.concatenate([geometry[role] for role in roles])
        required = np.max(np.abs(points[:, :2]) * self.slope, axis=1)
        return np.max(required + points[:, 2] - NEUTRAL[2])

    def at(self, eye):
        desired = self.neutral if np.array_equal(eye, NEUTRAL) else _tracked_surfaces(self.panes, self.width, eye)
        result = {}
        for roles, retreat in zip(self.groups, self.retreat):
            safe = desired
            if self.overflow(desired, roles) > retreat:
                safe = self.neutral
                low, high = 0., 1.
                group_panes = {role: self.panes[role] for role in roles}
                for _ in range(12):
                    mid = (low + high) / 2
                    candidate = _tracked_surfaces(group_panes, self.width, NEUTRAL + (eye - NEUTRAL) * mid)
                    if self.overflow(candidate, roles) <= retreat:
                        safe, low = candidate, mid
                    else:
                        high = mid
            for role in roles:
                result[role] = safe[role] if retreat == 0 else safe[role] - (0, 0, retreat)
        return result


def placement_group(panes, role):
    if role in ("Center", "Left", "Right") and panes.get("Center", {}).get("hinged_sides"):
        return tuple(r for r in ("Center", "Left", "Right") if r in panes)
    return (role,)


def workspace_world(panes, screen_width, eye):
    return BoundedWorkspace(panes, screen_width).at(eye)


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
    affected = (tuple(r for r in visible_roles if r in ("Center", "Left", "Right"))
                if role == "Center" and panes["Center"].get("hinged_sides") else (role,))
    pairs = [(a, b) for a, b in combinations(visible_roles, 2) if a in affected or b in affected]
    group = placement_group(panes, role)
    candidate = {r: panes[r] for r in group}
    candidate[role] = dict(panes[role])
    poses = (NEUTRAL,) if np.array_equal(eye, NEUTRAL) else (NEUTRAL, eye)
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
    reported_presence = None
    workspace = None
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
        eye, _ = tracker.latest
        if bridge:
            presence = tracker.presence.at(time.monotonic())
            if presence != reported_presence:
                bridge.publish_presence(presence)
                reported_presence = presence
        if bridge and eye is not reported_eye:
            bridge.publish_eye(eye)
            reported_eye = eye
        if draft:
            eye = frozen_eye
        if eye is not previous:
            panes = draft["panes"] if draft else settings
            if workspace is None or workspace.panes is not panes:
                workspace = BoundedWorkspace(panes, screen_width)
            geometry = workspace.at(eye)
            for index, role in enumerate(roles):
                p = panes[role]
                desktop, aspect = ms.aspects(p)
                if draft: desktop = draft["sources"][role]
                if role == main_role:
                    desktop = desktop_aspect
                pose_vertices(geometry[role], screen_width, desktop/aspect, packet[index])
            sys.stdout.buffer.write(memoryview(packet).cast("B"))
            sys.stdout.buffer.flush()
            previous = eye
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
                              wait_for_camera=args.stream_pose)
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
