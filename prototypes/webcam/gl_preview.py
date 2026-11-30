"""GPU composition for the live webcam test."""

import os
import time

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
os.environ.setdefault("SDL_MOUSE_FOCUS_CLICKTHROUGH", "1")
import cv2
import moderngl
import numpy as np
import pygame

from preview import NEUTRAL, EXIT, RECENTER, TITLE, VIEW_HEIGHT, VIEW_WIDTH
from preview import corners, image_corners, inside, label, project, scene_panels, screen_to_panel


VERTEX_SHADER = """
#version 330
in vec3 screen;
in vec2 uv;
out vec2 texcoord;
void main() {
    gl_Position = vec4(screen.xy * screen.z, 0.0, screen.z);
    texcoord = uv;
}
"""
FRAGMENT_SHADER = """
#version 330
uniform sampler2D image;
in vec2 texcoord;
out vec4 color;
void main() {
    color = texture(image, texcoord).bgra;
}
"""
SCREEN_QUAD = np.array([[0, 0], [VIEW_WIDTH, 0], [VIEW_WIDTH, VIEW_HEIGHT], [0, VIEW_HEIGHT]], dtype=np.float32)
TEX_COORDS = np.array([[0, 0], [1, 0], [1, 1], [0, 1]], dtype=np.float32)
STRIP = [0, 1, 3, 2]


def make_hud(status, workspace, desktops=False):
    image = np.zeros((VIEW_HEIGHT, VIEW_WIDTH, 3), dtype=np.uint8)
    label(image, status, (34, 45), .65, (197, 211, 196))
    if desktops:
        label(image, "Exit from VRM controls on the center taskbar   |   Ctrl+Alt+F12", (34, VIEW_HEIGHT - 31), .61)
    else:
        label(image, "Right-click a panel to work in its original window." if workspace else "Click a button in the center, then lean and click another.", (34, VIEW_HEIGHT - 31), .61)
        for (x, y, w, h), caption in ((RECENTER, "Recenter"), (EXIT, "Exit")):
            cv2.rectangle(image, (x, y), (x + w, y + h), (46, 48, 51), -1)
            label(image, caption, (x + 15, y + 24))
    alpha = cv2.inRange(image, (0, 0, 0), (0, 0, 0))
    cv2.bitwise_not(alpha, dst=alpha)
    return cv2.merge((image, alpha))


def run(tracker, screen_width, fullscreen, live, side_apps=None, output=None):
    center, sides, sample = scene_panels()
    pygame.display.init()
    try:
        pygame.display.gl_set_attribute(pygame.GL_CONTEXT_MAJOR_VERSION, 3)
        pygame.display.gl_set_attribute(pygame.GL_CONTEXT_MINOR_VERSION, 3)
        pygame.display.gl_set_attribute(pygame.GL_CONTEXT_PROFILE_MASK, pygame.GL_CONTEXT_PROFILE_CORE)
        pygame.display.set_caption(TITLE)
        flags = pygame.OPENGL | pygame.DOUBLEBUF | (pygame.FULLSCREEN if fullscreen else 0)
        desktop = pygame.display.get_desktop_sizes()[0]
        if output:
            import ctypes
            import win32api
            import win32gui
            import win32con
            info = next(m for h, _, _ in win32api.EnumDisplayMonitors()
                        if (m := win32api.GetMonitorInfo(h))["Device"] == output)
            l, t, r, b = info["Monitor"]
            pygame.display.set_mode((r-l, b-t), pygame.OPENGL | pygame.DOUBLEBUF | pygame.NOFRAME, vsync=1)
            hwnd = pygame.display.get_wm_info()["window"]
            win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, l, t, r-l, b-t, win32con.SWP_NOACTIVATE)
            if win32gui.GetWindowRect(hwnd) != (l, t, r, b):
                raise RuntimeError("Projection window did not reach its physical output")
            context_size = (r-l, b-t)
            from ctypes.wintypes import RECT
            bounds = RECT(side_apps[0].bounds[0], live.bounds[1], side_apps[1].bounds[2], live.bounds[3])
            win32api.SetCursorPos((live.bounds[0]+960, live.bounds[1]+540))
            if not ctypes.windll.user32.ClipCursor(ctypes.byref(bounds)):
                raise RuntimeError("Windows declined desktop pointer confinement")
        else:
            pygame.display.set_mode(desktop if fullscreen else (VIEW_WIDTH, VIEW_HEIGHT), flags, vsync=1)
        context = moderngl.create_context(require=330)
        render_scene(context, tracker, screen_width, live, center, sides, sample, side_apps, bool(output), context_size if output else pygame.display.get_window_size())
    finally:
        if output:
            ctypes.windll.user32.ClipCursor(None)
        pygame.display.quit()


def render_scene(context, tracker, screen_width, live, center, sides, sample, side_apps, desktops, viewport):
    program = context.program(vertex_shader=VERTEX_SHADER, fragment_shader=FRAGMENT_SHADER)
    vertices = context.buffer(reserve=4 * 5 * 4, dynamic=True)
    mesh = context.vertex_array(program, [(vertices, "3f 2f", "screen", "uv")])
    context.enable(moderngl.BLEND)
    context.blend_func = (moderngl.SRC_ALPHA, moderngl.ONE_MINUS_SRC_ALPHA)

    def texture(image):
        height, width, components = image.shape
        result = context.texture((width, height), components, memoryview(image), alignment=1)
        result.filter = (moderngl.LINEAR, moderngl.LINEAR)
        result.repeat_x = result.repeat_y = False
        return result

    def draw(image, quad, depth):
        ndc = quad * (2.0 / VIEW_WIDTH, -2.0 / VIEW_HEIGHT) + (-1, 1)
        values = np.column_stack((ndc, depth, TEX_COORDS)).astype(np.float32)[STRIP]
        vertices.write(values.tobytes())
        image.use()
        mesh.render(mode=moderngl.TRIANGLE_STRIP)

    def draw_panel(image, geometry, eye):
        world = corners(*geometry, eye)
        quad = project(world, screen_width)
        draw(image, quad, NEUTRAL[2] - world[:, 2])
        return quad

    print(f"GPU preview: {context.info['GL_RENDERER']}; viewport {viewport}.", flush=True)
    display_hz = pygame.display.get_current_refresh_rate()
    clock = pygame.time.Clock()
    frames = 0
    started = time.perf_counter()
    next_report = started + 5
    intervals = []
    previous_swap = None
    previous_eye = None
    pose_updates = 0
    camera_frames = tracker.frames
    last_frame = live.frame
    live_texture = texture(last_frame)
    sample_texture = texture(sample)
    side_textures = [(position, width, height, texture(image)) for position, width, height, image in sides]
    previous_status = None
    hud = None
    mappings = []
    apps = [*(side_apps or (None, None)), live]
    geometries = [*(side[:3] for side in sides), center]
    app_textures = [None, None, live_texture]
    last_images = [None, None, last_frame]
    placeholders = [side_textures[0][3], side_textures[1][3], sample_texture]
    try:
        while True:
            if desktops:
                import ctypes
                from ctypes.wintypes import RECT
                import win32api
                # Windows can release a clip when foreground ownership changes.
                # Preserve any narrower clip installed by the foreground game.
                if frames % 12 == 0:
                    clip = RECT()
                    if ctypes.windll.user32.GetClipCursor(ctypes.byref(clip)):
                        bounds = RECT(side_apps[0].bounds[0], live.bounds[1],
                                      side_apps[1].bounds[2], live.bounds[3])
                        if clip.left < bounds.left or clip.right > bounds.right or clip.top < bounds.top or clip.bottom > bounds.bottom:
                            ctypes.windll.user32.ClipCursor(ctypes.byref(bounds))
                if any(app.closed for app in apps):
                    raise RuntimeError("Desktop capture stopped")
                if all(win32api.GetAsyncKeyState(key) & 0x8000 for key in (0x11, 0x12, 0x7b)):
                    return
            for event in pygame.event.get():
                if event.type == pygame.QUIT or (event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE):
                    return
                if desktops or event.type != pygame.MOUSEBUTTONDOWN or event.button not in (1, 3):
                    continue
                width, height = pygame.display.get_window_size()
                pos = (event.pos[0] * VIEW_WIDTH / width, event.pos[1] * VIEW_HEIGHT / height)
                if inside(pos, EXIT):
                    return
                if inside(pos, RECENTER):
                    tracker.recenter.set()
                else:
                    for source, inverse, size in reversed(mappings):
                        point = screen_to_panel(pos, inverse, size)
                        if point is None:
                            continue
                        if event.button == 3 and side_apps:
                            import win32gui
                            import win32con
                            pygame.display.iconify()
                            win32gui.ShowWindow(source.window, win32con.SW_SHOW)
                            try:
                                win32gui.SetForegroundWindow(source.window)
                            except OSError:
                                pass
                        else:
                            try:
                                source.click(*point)
                            except OSError:
                                pass
                        break

            eye, status = tracker.latest
            if eye is not previous_eye:
                pose_updates += 1
                previous_eye = eye
            if live.closed:
                status = "The live app closed"
            if status != previous_status:
                if hud is not None:
                    hud.release()
                hud = texture(make_hud(status, side_apps is not None, desktops))
                previous_status = status

            context.viewport = (0, 0, *viewport)
            context.clear(.043, .047, .051)
            next_mappings = []
            for i, (source, geometry) in enumerate(zip(apps, geometries)):
                if source is None or source.closed:
                    draw_panel(placeholders[i], geometry, eye)
                    continue
                image = source.frame
                h, w = image.shape[:2]
                if image is not last_images[i]:
                    if app_textures[i] is None or app_textures[i].size != (w, h):
                        if app_textures[i] is not None:
                            app_textures[i].release()
                        app_textures[i] = texture(image)
                    else:
                        app_textures[i].write(memoryview(image), alignment=1)
                    last_images[i] = image
                position, width, height = geometry
                width = min(width, height * w / h)
                quad = draw_panel(app_textures[i], (position, width, width*h/w), eye)
                inverse = cv2.getPerspectiveTransform(quad, image_corners(w, h))
                next_mappings.append((source, inverse, (w, h)))
            draw(hud, SCREEN_QUAD, np.ones(4))
            pygame.display.flip()
            mappings = next_mappings

            frames += 1
            now = time.perf_counter()
            if previous_swap is not None:
                intervals.append((now - previous_swap) * 1000)
            previous_swap = now
            if now >= next_report:
                p95 = np.percentile(intervals, 95) if intervals else 0
                seconds = now - started
                received = tracker.frames
                print(f"GPU preview: {frames/seconds:.1f} swaps/s, p95 interval {p95:.2f} ms, "
                      f"{(received-camera_frames)/seconds:.1f} camera frames/s, "
                      f"{pose_updates/seconds:.1f} pose updates/s ({status}).", flush=True)
                camera_frames = received
                frames, pose_updates, started, next_report = 0, 0, now, now + 5
                intervals.clear()
            clock.tick(max(60, display_hz or 120))
    finally:
        if hud is not None:
            hud.release()
        for _, _, _, side in side_textures:
            side.release()
        sample_texture.release()
        for app_texture in app_textures:
            if app_texture is not None:
                app_texture.release()
        mesh.release()
        vertices.release()
        program.release()
