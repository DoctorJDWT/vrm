"""Assign native app windows to the tracked projector without creating virtual displays."""
import ctypes
from collections import deque
from ctypes import wintypes
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import time

import pywintypes
import win32api as api
import win32con as con
import win32event
import win32gui as gui
import win32process

import monitor_settings as ms

USER = ctypes.windll.user32
ZONE_PATH = ms.PATH.with_name("window-zones.json")
MOVE_START, MOVE_END = 0x000A, 0x000B
DESTROY, LOCATION = 0x8001, 0x800B
EventProc = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND,
                              wintypes.LONG, wintypes.LONG, wintypes.DWORD, wintypes.DWORD)
USER.SetWinEventHook.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE, EventProc,
                                 wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]
USER.SetWinEventHook.restype = wintypes.HANDLE
USER.UnhookWinEvent.argtypes = [wintypes.HANDLE]
USER.IsZoomed.argtypes = [wintypes.HWND]


def from_monitor_layout(screen_width, settings=None):
    from preview import NEUTRAL, VIEW_HEIGHT, VIEW_WIDTH, project, workspace_world
    settings = settings or ms.load()
    layout = {role: settings[role] for role in ms.ALL_ROLES if role in settings
              and (role == "Center" or settings[role].get("enabled", True))}
    geometry = workspace_world(layout, screen_width, NEUTRAL)
    zones = {}
    for role in layout:
        points = project(geometry[role], screen_width) / (VIEW_WIDTH, VIEW_HEIGHT)
        l, t = points.min(axis=0).clip(0, 1)
        r, b = points.max(axis=0).clip(0, 1)
        if l < r and t < b:
            zones[role] = (float(l), float(t), float(r), float(b))
    if not zones:
        raise ValueError("No visible monitor rectangles to import.")
    return zones


def load_zones(screen_width):
    if not ZONE_PATH.exists():
        return from_monitor_layout(screen_width)
    zones = json.loads(ZONE_PATH.read_text(encoding="utf-8"))
    if not isinstance(zones, dict) or not 1 <= len(zones) <= 9:
        raise ValueError("Invalid saved Window mode layout.")
    for role, rect in zones.items():
        if role not in ms.ALL_ROLES or not isinstance(rect, list) or len(rect) != 4 or not all(
                type(n) in (float, int) and math.isfinite(n) for n in rect):
            raise ValueError("Invalid saved window zone.")
        l, t, r, b = rect
        if not (0 <= l < r <= 1 and 0 <= t < b <= 1):
            raise ValueError("Saved zone extends outside the display.")
    return zones


def pixel_zones(zones, bounds):
    x, y, r, b = bounds
    return {name: (x + round(l*(r-x)), y + round(t*(b-y)), x + round(right*(r-x)), y + round(bottom*(b-y)))
            for name, (l, t, right, bottom) in zones.items()}


def zone_at(zones, point):
    x, y = point
    hits = [(name, (r-l)*(b-t)) for name, (l, t, r, b) in zones.items() if l <= x < r and t <= y < b]
    return min(hits, key=lambda hit: hit[1])[0] if hits else None


def eligible(hwnd):
    return (hwnd and gui.IsWindow(hwnd) and gui.IsWindowVisible(hwnd) and not gui.IsIconic(hwnd)
            and gui.GetAncestor(hwnd, con.GA_ROOT) == hwnd and not gui.GetWindow(hwnd, con.GW_OWNER)
            and not gui.GetWindowLong(hwnd, con.GWL_EXSTYLE) & con.WS_EX_TOOLWINDOW
            and win32process.GetWindowThreadProcessId(hwnd)[1] != os.getpid()
            and gui.GetClassName(hwnd) not in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW")
            and bool(gui.GetWindowText(hwnd)))


class WindowManager:
    home_bounds = None

    def __init__(self, root, zones, bounds, status, *, home=None, home_display=None):
        self.root, self.bounds, self.zones, self.status = root, bounds, zones, status
        self.assigned, self.pending, self.cooldown = {}, {}, {}
        self.dragging = set()
        self.hooks, self.keys = [], []
        self.events = deque()
        self.pump_timer = None
        self.callback = EventProc(self.enqueue)
        self.hwnd = self.atom = None
        self.projector = 0
        self.home_display = home_display
        if home_display:
            self.home_bounds = api.GetMonitorInfo(api.MonitorFromPoint((0, 0), con.MONITOR_DEFAULTTOPRIMARY))["Monitor"]
        self.main = home or ms.load_preference(ms.PATH.with_name("window-main-zone.json"), "Center")
        if self.main not in zones:
            self.main = "Center"
        self.wallpaper_title = None
        self.excluded = set()
        self.last_foreground = None
        self.benchmark = None
        self.classname = f"VRMWindowZones-{os.getpid()}"
        try:
            wc = gui.WNDCLASS()
            wc.hInstance = api.GetModuleHandle(None)
            wc.lpszClassName, wc.lpfnWndProc = self.classname, self.message
            self.atom = gui.RegisterClass(wc)
            self.hwnd = gui.CreateWindow(self.atom, "", 0, 0, 0, 0, 0, -3, 0, wc.hInstance, None)
            for number in range(1, 10):
                if USER.RegisterHotKey(wintypes.HWND(self.hwnd), number, 0x4003, ord(str(number))):
                    self.keys.append(number)
            for first, last in ((MOVE_START, MOVE_END), (DESTROY, DESTROY), (LOCATION, LOCATION),
                                (con.EVENT_SYSTEM_FOREGROUND, con.EVENT_SYSTEM_FOREGROUND),
                                (con.EVENT_SYSTEM_MINIMIZESTART, con.EVENT_SYSTEM_MINIMIZEEND)):
                hook = USER.SetWinEventHook(first, last, None, self.callback, 0, 0, 2)  # OUTOFCONTEXT | SKIPOWNPROCESS
                if not hook:
                    raise OSError("Windows could not register the window placement event hook.")
                self.hooks.append(hook)
            self.pump_timer = root.after(20, self.drain)
        except Exception:
            self.close()
            raise

    def message(self, hwnd, msg, w, l):
        if msg == 0x8066:
            self.events.append(("benchmark", w, None))
            return 0
        commands = {0x8062: "pick", 0x8063: "assign", 0x806b: "main"}
        if msg in commands and 0 <= w < len(self.zones):
            self.events.append((commands[msg], l, list(self.zones)[w]))
            return 0
        if msg == con.WM_HOTKEY and 1 <= w <= len(self.zones):
            self.events.append(("assign", gui.GetForegroundWindow(), list(self.zones)[w-1]))
            return 0
        return gui.DefWindowProc(hwnd, msg, w, l)

    def enqueue(self, hook, event, hwnd, obj, child, thread, stamp):
        # Win32 delivers callbacks inside Tcl's native message loop. Calling Tk
        # here can re-enter _tkinter while its Python thread state is detached.
        if not hwnd or obj or child:
            return
        if event not in (MOVE_START, MOVE_END, con.EVENT_SYSTEM_FOREGROUND) and hwnd not in self.assigned:
            return
        drop = None
        if event == MOVE_END and not api.GetAsyncKeyState(con.VK_SHIFT) & 0x8000:
            drop = gui.GetCursorPos()
        self.events.append((event, hwnd, drop))

    def drain(self):
        try:
            while self.events:
                self.event(*self.events.popleft())
        finally:
            self.pump_timer = self.root.after(20, self.drain)

    def event(self, event, hwnd, drop):
        try:
            if event == "benchmark":
                if self.benchmark:
                    self.benchmark.Close()
                self.benchmark = api.OpenProcess(con.SYNCHRONIZE, False, hwnd) if hwnd else None
            elif event == "pick":
                self.choose_window(drop)
            elif event == "assign":
                self.assign(hwnd, drop)
            elif event == "main":
                self.set_main(drop)
            elif event == con.EVENT_SYSTEM_FOREGROUND:
                self.foreground_changed()
            elif event in (con.EVENT_SYSTEM_MINIMIZESTART, con.EVENT_SYSTEM_MINIMIZEEND):
                if hwnd in self.assigned:
                    self.sync(self.assigned[hwnd][0])
            elif event == DESTROY:
                self.forget(hwnd)
            elif event == MOVE_START and eligible(hwnd):
                self.dragging.add(hwnd)
            elif event == MOVE_END and hwnd in self.dragging:
                self.dragging.discard(hwnd)
                role = None
                if drop and self.projector and gui.IsWindow(self.projector):
                    _, index = gui.SendMessageTimeout(self.projector, 0x8061, *drop, con.SMTO_ABORTIFHUNG, 200)
                    if 1 <= index <= len(self.zones):
                        role = list(self.zones)[index-1]
                if role:
                    self.assign(hwnd, role)
                else:
                    self.forget(hwnd)
            elif event == LOCATION and hwnd in self.assigned and hwnd not in self.dragging and hwnd not in self.pending:
                self.pending[hwnd] = self.root.after(65, self.check_fullscreen, hwnd)
        except pywintypes.error:
            self.forget(hwnd)

    def check_fullscreen(self, hwnd):
        self.pending.pop(hwnd, None)
        try:
            entry = self.assigned.get(hwnd)
            if not entry or hwnd in self.dragging or not eligible(hwnd):
                return
            role, pid, _ = entry
            if win32process.GetWindowThreadProcessId(hwnd)[1] != pid:
                self.forget(hwnd)
                return
            rect = gui.GetWindowRect(hwnd)
            x, y, r, b = rect
            l, t, right, bottom = self.bounds
            covers = x <= l+1 and y <= t+1 and r >= right-1 and b >= bottom-1
            if rect != self.zones[role] and (self.intersects_home(rect) or USER.IsZoomed(hwnd) or covers):
                # Allow apps to settle a fullscreen transition without fighting an app
                # that continuously reapplies its swap-chain dimensions.
                delay = self.cooldown.get(hwnd, 0) - time.monotonic()
                if delay <= 0:
                    if self.place(hwnd, role) is False:
                        self.restore(hwnd, to_home=True)
                else:
                    self.pending[hwnd] = self.root.after(math.ceil(1000 * delay), self.check_fullscreen, hwnd)
        except pywintypes.error:
            self.forget(hwnd)

    def intersects_home(self, rect):
        if self.home_bounds is None:
            return False
        l, t, r, b = rect
        x, y, right, bottom = self.home_bounds
        return l < right and r > x and t < bottom and b > y

    def place(self, hwnd, role):
        l, t, r, b = self.zones[role]
        if USER.IsZoomed(hwnd):
            gui.ShowWindow(hwnd, con.SW_RESTORE)
        self.cooldown[hwnd] = time.monotonic() + .35
        flags = con.SWP_NOZORDER | con.SWP_NOACTIVATE
        if gui.GetWindowRect(hwnd) == self.bounds and not gui.GetWindowLong(hwnd, con.GWL_STYLE) & con.WS_CAPTION:
            # Chromium adjusts WINDOWPOS back to the monitor rectangle during F11.
            # Still deliver WM_WINDOWPOSCHANGED/WM_SIZE so it lays out the new viewport.
            flags |= con.SWP_NOSENDCHANGING
        gui.SetWindowPos(hwnd, 0, l, t, r-l, b-t, flags)
        actual = gui.GetWindowRect(hwnd)
        if self.intersects_home(actual):
            gui.SetWindowPos(hwnd, 0, l, t, r-l, b-t, flags | con.SWP_NOSENDCHANGING)
            actual = gui.GetWindowRect(hwnd)
            if self.intersects_home(actual):
                self.status(f"{role}: the app could not leave the virtual home display.")
                return False
        self.status(f"Window placed in {role}." if actual == (l,t,r,b)
                    else f"{role}: the app adjusted its window size.")
        return True

    def assign(self, hwnd, role):
        try:
            if hwnd and gui.IsIconic(hwnd) and role in self.zones:
                gui.ShowWindow(hwnd, con.SW_RESTORE)
            if (not eligible(hwnd) or hwnd in self.excluded or role not in self.zones
                    or gui.GetWindowText(hwnd) == self.wallpaper_title):
                return
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            prior = self.assigned.get(hwnd)
            if role == self.main:
                if prior:
                    self.restore(hwnd)
                if self.home_display:
                    self.move_to_home(hwnd)
                gui.SetForegroundWindow(hwnd)
                return
            placement = prior[2] if prior and prior[1] == pid else gui.GetWindowPlacement(hwnd)
            if not self.place(hwnd, role):
                if prior:
                    self.restore(hwnd, to_home=True)
                else:
                    gui.SetWindowPlacement(hwnd, placement)
                return
            for other, entry in list(self.assigned.items()):
                if other != hwnd and entry[0] == role:
                    self.restore(other, to_home=True)
            self.assigned[hwnd] = (role, pid, placement)
            if prior and prior[0] != role:
                self.sync(prior[0])
            self.sync(role)
        except pywintypes.error as exc:
            self.status(f"Windows declined the move. {exc.strerror}")

    def set_main(self, role):
        if role not in self.zones or (self.home_display and role != self.main):
            return
        old = self.main
        if old != role:
            try:
                ms.save(role, destination=ms.PATH.with_name("window-main-zone.json"))
            except OSError as error:
                self.status(f"Could not save main desktop: {error}")
                return
        self.main = role
        if self.projector:
            gui.PostMessage(self.projector, 0x8068, list(self.zones).index(role), 0)
        for hwnd, (assigned, pid, _) in list(self.assigned.items()):
            if assigned == role and role != old:
                if gui.IsWindow(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == pid:
                    self.assign(hwnd, old)
                    if self.assigned.get(hwnd, (None,))[0] == role:
                        self.restore(hwnd)
                else:
                    self.forget(hwnd)
        self.sync(role)

    def forget(self, hwnd):
        entry = self.assigned.pop(hwnd, None)
        if entry:
            self.sync(entry[0])
        self.dragging.discard(hwnd)
        self.cooldown.pop(hwnd, None)
        if timer := self.pending.pop(hwnd, None):
            self.root.after_cancel(timer)

    def sync(self, role):
        if not self.projector or not gui.IsWindow(self.projector) or role not in self.zones:
            return
        source = 0 if role == self.main else next((hwnd for hwnd, (name, pid, _) in self.assigned.items() if name == role
                       and gui.IsWindow(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
                       and not gui.IsIconic(hwnd)), 0)
        if source and not gui.GetWindowLong(source, con.GWL_EXSTYLE) & con.WS_EX_TOPMOST:
            # The source keeps normal keyboard focus and WGC continues capturing it
            # while occluded. Keep its unwarped rectangle out of the projected scene.
            gui.SetWindowPos(source, con.HWND_BOTTOM, 0,0,0,0,
                             con.SWP_NOACTIVATE | con.SWP_NOMOVE | con.SWP_NOSIZE)
        gui.PostMessage(self.projector, 0x8060, list(self.zones).index(role), source)
        self.foreground_changed(force=True)

    def foreground_changed(self, force=False):
        if not self.projector or not gui.IsWindow(self.projector):
            return
        front = gui.GetForegroundWindow()
        if not front or not gui.IsWindow(front):
            return
        # Workspace controls manage their own z-order.
        if front == self.last_foreground and not force:
            return
        self.last_foreground = front
        pid = win32process.GetWindowThreadProcessId(front)[1]
        if pid in (os.getpid(), win32process.GetWindowThreadProcessId(self.projector)[1]):
            return
        if (self.home_display and front not in self.assigned and eligible(front)
                and gui.GetWindowText(front) != self.wallpaper_title):
            self.move_to_home(front)
        if not gui.GetWindowLong(self.projector, con.GWL_EXSTYLE) & con.WS_EX_TOPMOST:
            gui.PostMessage(self.projector, 0x8067, 1, 0)
        elif gui.GetWindowLong(front, con.GWL_EXSTYLE) & con.WS_EX_TOPMOST:
            gui.SetWindowPos(self.projector, con.HWND_TOPMOST, 0, 0, 0, 0,
                             con.SWP_NOACTIVATE | con.SWP_NOMOVE | con.SWP_NOSIZE)

    def move_to_home(self, hwnd):
        monitor = api.MonitorFromWindow(hwnd, con.MONITOR_DEFAULTTONEAREST)
        if api.GetMonitorInfo(monitor)["Device"] == self.home_display:
            return
        home = api.GetMonitorInfo(api.MonitorFromPoint((0, 0), con.MONITOR_DEFAULTTOPRIMARY))
        if home["Device"] != self.home_display:
            return
        left, top, right, bottom = home["Work"]
        zoomed = USER.IsZoomed(hwnd)
        if zoomed:
            gui.ShowWindow(hwnd, con.SW_RESTORE)
        x, y, r, b = gui.GetWindowRect(hwnd)
        width, height = min(r - x, right - left), min(b - y, bottom - top)
        gui.SetWindowPos(hwnd, 0, left + (right - left - width) // 2, top + (bottom - top - height) // 2,
                         width, height, con.SWP_NOACTIVATE | con.SWP_NOZORDER)
        if zoomed:
            gui.ShowWindow(hwnd, con.SW_MAXIMIZE)

    def restore(self, hwnd, *, to_home=False):
        _, pid, original = self.assigned[hwnd]
        self.forget(hwnd)
        try:
            if gui.IsWindow(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == pid:
                gui.SetWindowPlacement(hwnd, original)
                if to_home and self.home_display:
                    self.move_to_home(hwnd)
        except pywintypes.error:
            pass  # Window exited or changed integrity level during shutdown.

    def layout(self, zones, bounds):
        self.zones, self.bounds = zones, bounds
        for hwnd, (role, _, _) in list(self.assigned.items()):
            if role in zones:
                self.assign(hwnd, role)
            else:
                self.restore(hwnd, to_home=True)

    def close(self):
        if self.benchmark:
            self.benchmark.Close()
        if self.pump_timer is not None:
            self.root.after_cancel(self.pump_timer)
        for hook in self.hooks:
            USER.UnhookWinEvent(hook)
        for hwnd in list(self.assigned):
            self.restore(hwnd)
        if self.hwnd:
            for number in self.keys:
                USER.UnregisterHotKey(wintypes.HWND(self.hwnd), number)
            gui.DestroyWindow(self.hwnd)
        if self.atom:
            gui.UnregisterClass(self.classname, api.GetModuleHandle(None))

    def measuring(self):
        if self.benchmark and win32event.WaitForSingleObject(self.benchmark, 0) == 0:
            self.benchmark.Close()
            self.benchmark = None
        return self.benchmark is not None


    def choose_window(self, selected):
        if self.projector and gui.IsWindow(self.projector):
            gui.PostMessage(self.projector, 0x806a, list(self.zones).index(selected), 0)


class WindowWorkspace:
    def __init__(self, screen_width):
        self.width = screen_width
        self.profile = ms.PATH.with_name("window-layout.json")
        self.manager = None
        self.returning = {}
        self.home = None
        self.home_display = None

    def settings(self):
        if self.profile.exists():
            return ms.load(self.profile)
        settings = ms.load()
        if not ZONE_PATH.exists():
            return settings
        # Older Window mode profiles stored only screen-space bounds. Carry their
        # positions and sizes forward while retaining the monitor profile's angles.
        legacy = load_zones(self.width)
        if "Center" not in legacy:
            first = next(iter(legacy))
            legacy["Center"] = legacy.pop(first)
        for role in legacy:
            settings.setdefault(role, ms.defaults((role,))[role])
        for role,pane in settings.items():
            pane["enabled"] = role in legacy
        baseline = from_monitor_layout(self.width, settings)
        if all(role in baseline and max(abs(a-b) for a,b in zip(baseline[role],rect)) < .0001
               for role,rect in legacy.items()):
            return settings
        settings["Center"]["hinged_sides"] = False
        for _ in range(6):
            projected = from_monitor_layout(self.width, settings)
            for role, (l,t,r,b) in legacy.items():
                if role not in projected:
                    continue
                x,y,right,bottom = projected[role]
                p = settings[role]
                p["x"] = max(-100,min(100,p["x"]+50*(l+r-x-right)))
                p["y"] = max(-100,min(100,p["y"]+50*(t+b-y-bottom)))
                factor = min((r-l)/(right-x), (b-t)/(bottom-y))
                p["scale"] = max(ms.MIN_SCALE,min(ms.MAX_SCALE,p["scale"]*factor))
        return settings

    def attach(self, root, settings, bounds, wallpaper_title):
        self.manager = WindowManager(root, self.rects(settings, bounds), bounds, print,
                                     home=self.home, home_display=self.home_display)
        self.manager.wallpaper_title = wallpaper_title

    def rects(self, settings, bounds):
        zones = pixel_zones(from_monitor_layout(self.width, settings), bounds)
        # Windows render into rectangular backing windows with the configured source aspect.
        # The compositor maps these into the actual tilted or curved surfaces.
        for role, (l,t,r,b) in zones.items():
            aspect = ms.aspects(settings[role])[0]
            w = max(1, min(r-l, round((b-t)*aspect)))
            h = max(1, round(w/aspect))
            x,y = (l+r-w)//2, (t+b-h)//2
            zones[role] = (x,y,x+w,y+h)
        return zones

    def ready(self, projector):
        self.manager.projector = projector
        self.manager.excluded.add(projector)
        self.manager.set_main(self.manager.main)
        for hwnd, (role,pid) in self.returning.items():
            if gui.IsWindow(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == pid:
                self.manager.assign(hwnd,role)
        if self.home_display:
            def move_app(hwnd, _):
                try:
                    if (hwnd not in self.manager.assigned and hwnd not in self.manager.excluded and eligible(hwnd)
                            and gui.GetWindowText(hwnd) != self.manager.wallpaper_title):
                        self.manager.move_to_home(hwnd)
                except pywintypes.error:
                    pass  # App exited or rejects placement.
                return True
            gui.EnumWindows(move_app, None)

    def detach(self):
        if self.manager:
            self.returning = {hwnd:(role,pid) for hwnd,(role,pid,_) in self.manager.assigned.items()}
            self.manager.close()
            self.manager = None


@dataclass
class WindowModeChange:
    mode: str
    workspace: WindowWorkspace
    home: str | None = None


def run(stop_event, screen_width, ready, notice="", *, workspace=None, output=None, home_slot=None, home=None):
    import desktop_session as session
    workspace = workspace or WindowWorkspace(screen_width)
    workspace.home = workspace.home_display = None
    settings = workspace.settings()
    physical = output or session.physical_output(session.displays(), session.virtual_groups())
    home_path = ms.PATH.with_name("hybrid-home-zone.json")
    if home_slot:
        roles = session.active_roles(settings, len(ms.ALL_ROLES))
        home = home or ms.load_preference(home_path, ms.load_preference(
            ms.PATH.with_name("window-main-zone.json"), "Center"))
        if home not in roles:
            home = "Center"
    reopen = None
    previous = None
    native_settings = None
    while True:
        devices = dict.fromkeys(session.active_roles(settings, len(ms.ALL_ROLES)), physical)
        if home_slot:
            candidate = {key: settings[home][key] for key in ("width", "height", "orientation", "refresh_hz")}
            if native_settings != candidate:
                try:
                    configured, _ = session.configure(physical, {"Center": home_slot},
                                                       {"Center": {**ms.defaults(("Center",))["Center"], **candidate}})
                except (ValueError, RuntimeError, pywintypes.error) as error:
                    if previous is None:
                        raise
                    settings, home = previous
                    previous = native_settings = None
                    reopen = None
                    notice = f"The previous virtual home was restored. {error}"
                    continue
                workspace.home_display = configured["Center"]
                native_settings = candidate
            workspace.home = home
            devices[home] = workspace.home_display

        def started():
            if previous is not None:
                ms.save(settings, destination=workspace.profile)
            if home_slot:
                ms.save(home, destination=home_path)
            if ready:
                ready()

        try:
            request = session.run_preview(devices, physical, settings=settings, layout_notice=notice,
                                          capacity=len(ms.ALL_ROLES), reopen=reopen, on_ready=started,
                                          window_workspace=workspace, stop_event=stop_event)
        except session.PreviewStartupError as error:
            if previous is None:
                raise
            settings, home = previous
            previous = native_settings = None
            reopen = None
            notice = f"The previous workspace layout was restored. {error}"
            continue
        previous = None
        if request in ("restart", "recover-display", "resume-workspace"):
            return WindowModeChange(request, workspace, home)
        if isinstance(request, WindowModeChange):
            if home_slot and request.mode == "hybrid":
                previous = settings, home
                home, reopen = request.home, "settings"
                continue
            return request
        if not isinstance(request, tuple):
            return request
        previous = settings, home
        settings, reopen = request
        notice = ""
