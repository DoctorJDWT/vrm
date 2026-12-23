"""Host a tracked monitor workspace and restore the initial Windows layout on exit."""
import ctypes
from ctypes import wintypes
import json
import mmap
import os
import re
import uuid
import winreg
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path
import subprocess
import struct
import sys
import tkinter as tk
from tkinter import filedialog
from tempfile import NamedTemporaryFile
import time

from camera_presence import AUTO_HIDE_DELAY_SECONDS, AWAY, PRESENT, UNKNOWN
import monitor_settings as ms
from settings_pages import (SECTIONS, SettingsWidgets, build_display_picker, build_saved_layouts,
                            build_tutorial, build_manual_viewer, remembered_page)
import recovery
import pywintypes
import win32api as api
import win32con as con
import win32gui as gui
import win32process
import win32service
import win32event

USER = ctypes.windll.user32
USER.GetPropW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
USER.GetPropW.restype = wintypes.HANDLE
USER.RegisterSuspendResumeNotification.argtypes = [wintypes.HANDLE, wintypes.DWORD]
USER.RegisterSuspendResumeNotification.restype = wintypes.HANDLE
USER.UnregisterSuspendResumeNotification.argtypes = [wintypes.HANDLE]
USER.RegisterPowerSettingNotification.argtypes = [wintypes.HANDLE, ctypes.c_char_p, wintypes.DWORD]
USER.RegisterPowerSettingNotification.restype = wintypes.HANDLE
USER.UnregisterPowerSettingNotification.argtypes = [wintypes.HANDLE]
CONSOLE_DISPLAY_STATE = uuid.UUID('6fe69556-704a-47a0-8f24-c28d936fda47').bytes_le
POWER_SETTING_CHANGE = 0x8013
HERE = Path(__file__).resolve().parent
shutdown_event = None
WORKSPACE_ICON = HERE.parents[1] / "assets" / "vrm-workspace.ico"
HIGH_REFRESH_LABEL = "Use higher physical refresh"
# Matches Projector.RestartWorkspaceExitCode in the renderer.
PROJECTOR_RESTART_EXIT_CODE = 2
WORKSPACE_RESTART_INTERVAL = 60


def set_background(path):
    target = Path(os.environ["LOCALAPPDATA"]) / "VRM" / "background.png"
    if path is None:
        target.unlink(missing_ok=True)
        return
    from PIL import Image, ImageOps
    target.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(path) as image:
        image = ImageOps.exif_transpose(image).convert("RGBA")
        with NamedTemporaryFile(dir=target.parent, delete=False) as temp:
            name = temp.name
        try:
            image.save(name, format="PNG")
            os.replace(name, target)
        finally:
            Path(name).unlink(missing_ok=True)


def adapters():
    result = []
    for i in range(128):
        try:
            result.append(api.EnumDisplayDevices(None, i))
        except pywintypes.error:
            break
    return result


def displays():
    return {info["Device"]: info for handle, _, _ in api.EnumDisplayMonitors()
            if (info := api.GetMonitorInfo(handle))}


def physical_output(current, groups, allow_active_virtual=False, allow_virtual_primary=False):
    virtual = {name for names in groups.values() for name in names}
    physical = current.keys() - virtual
    if allow_active_virtual and allow_virtual_primary and recovery.physical_path().exists():
        snapshot = json.loads(recovery.physical_path().read_text(encoding="utf-8"))
        selected = next((name for name in physical if recovery.monitor_id(name) == snapshot.get("output")), None)
        if selected:
            return selected
    if len(physical) == 1:
        output = next(iter(physical))
        if len(current) == 1 or (allow_active_virtual and (current[output]["Flags"] & 1 or allow_virtual_primary)):
            return output
    raise RuntimeError("In Windows Display Settings, enable only the physical monitor, then start VRM again.")


def stage(name, mode, primary=False):
    flags = con.CDS_UPDATEREGISTRY | con.CDS_NORESET | (con.CDS_SET_PRIMARY if primary else 0)
    code = api.ChangeDisplaySettingsEx(name, mode, flags)
    if code:
        raise recovery.DisplayTransitionError(f"Windows declined display mode for {name} ({code})")


def commit():
    code = api.ChangeDisplaySettingsEx()
    if code:
        raise recovery.DisplayTransitionError(f"Windows declined desktop layout ({code})")


def snapshot_windows():
    result = []
    def collect(hwnd, _):
        if not gui.IsWindowVisible(hwnd) or gui.GetWindow(hwnd, con.GW_OWNER):
            return True
        if hwnd == USER.GetShellWindow() or not gui.GetWindowText(hwnd):
            return True
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        try:
            result.append((hwnd, pid, gui.GetWindowPlacement(hwnd)))
        except pywintypes.error:
            pass  # A window can disappear during enumeration.
        return True
    gui.EnumWindows(collect, None)
    return result


def find_wallpaper_engine():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            steam = Path(winreg.QueryValueEx(key, "SteamPath")[0])
    except OSError:
        return None
    libraries = [steam]
    vdf = steam / "steamapps/libraryfolders.vdf"
    try:
        paths = re.findall(r'"path"\s*"([^"]+)"', vdf.read_text(encoding="utf-8", errors="replace"))
        libraries.extend(Path(path.replace("\\\\", "\\")) for path in paths)
    except OSError:
        pass
    return next((exe for library in libraries for name in ("wallpaper64.exe", "wallpaper32.exe")
                 if (exe := library / "steamapps/common/wallpaper_engine" / name).is_file()), None)


def display_wallpaper(engine, output):
    config = json.loads(engine.with_name("config.json").read_text(encoding="utf-8-sig"))
    general = config.get(api.GetUserName(), {}).get("general", {})
    monitor_map = general.get("user", {}).get("monitormap", {})
    try:
        # EDD_GET_DEVICE_INTERFACE_NAME returns the monitor ID used in Wallpaper Engine's map.
        device = api.EnumDisplayDevices(output, 0, 1).DeviceID
    except pywintypes.error:
        device = ""
    monitor_map = {key.casefold(): value for key, value in monitor_map.items()}
    for name in (device, output):
        monitor = monitor_map.get(name.replace("\\", "/").casefold())
        if monitor and type(monitor.get("location")) is int:
            break
    else:
        return None

    selections = general.get("wallpaperconfig", {}).get("selectedwallpapers", {})
    selection = selections.get(f"Monitor{monitor['location']}")
    if not selection or not isinstance(file := selection.get("file"), str) or not file:
        return None
    path = Path(file)
    if not path.is_absolute() or not path.is_file():
        return None
    manifest = path.with_name("project.json")
    if path.suffix.lower() == ".json" and manifest.is_file():
        project_file = ms.load_preference(manifest, {}).get("file")
        if isinstance(project_file, str) and path.parent / project_file == path:
            return manifest
    return path


def _wait_or_kill(process):
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _stop_tracker(process):
    try:
        if process.stdout is not None and not process.stdout.closed:
            process.stdout.close()
    finally:
        try:
            if process.poll() is None:
                process.terminate()
        finally:
            _wait_or_kill(process)


def _stop_projector(process, close):
    if process.poll() is None:
        try:
            close()
        finally:
            _wait_or_kill(process)


def _stop_verifier(process):
    try:
        process.wait(timeout=8)
    except subprocess.TimeoutExpired:
        process.terminate()
        _wait_or_kill(process)


class PreviewStartupError(RuntimeError):
    pass


class ProjectionWatchdog:
    sample = struct.Struct('<QIIII')
    stages = ('display-check', 'wait-for-slot', 'capture/background', 'compose', 'present', 'post-present')
    timeout = 20

    def __init__(self, resources, name):
        self.mapping = resources.enter_context(mmap.mmap(-1, self.sample.size, tagname=name))
        self.last_tick = 0
        self.last_progress = self.last_poll = None
        self.armed = False

    def check(self, now, active):
        tick, frames, timeouts, idle, stage = self.sample.unpack_from(self.mapping)
        if active and tick and not self.armed:
            print(f'Projection watchdog armed after first frame ({self.timeout}s timeout).', flush=True)
            self.armed = True
        gap = self.last_poll is None or now - self.last_poll > 3
        self.last_poll = now
        if not active or not tick or gap or tick != self.last_tick:
            self.last_tick = tick
            self.last_progress = now
            return None
        elapsed = now - self.last_progress
        if elapsed < self.timeout:
            return None
        try:
            api.GetCursorPos()
        except pywintypes.error:
            self.last_progress = now
            return None
        if self.sample.unpack_from(self.mapping)[0] != tick:
            return None
        location = self.stages[stage] if stage < len(self.stages) else 'unknown'
        return (f'no render progress for {elapsed:.1f}s; stage={location}, presents={frames}, '
                f'slot_timeouts={timeouts}, last_idle={bool(idle)}, qpc={tick}')


class WorkspacePower:
    def __init__(self, resources):
        self.suspended = False
        self.resumed = False
        self.screen_off = False
        window_class = gui.WNDCLASS()
        window_class.hInstance = api.GetModuleHandle(None)
        window_class.lpszClassName = "VrmWorkspacePower-" + uuid.uuid4().hex
        window_class.lpfnWndProc = self.window_proc
        atom = gui.RegisterClass(window_class)
        resources.callback(gui.UnregisterClass, atom, window_class.hInstance)
        self.hwnd = gui.CreateWindow(atom, "", 0, 0, 0, 0, 0, 0, 0, window_class.hInstance, None)
        resources.callback(gui.DestroyWindow, self.hwnd)
        display = USER.RegisterPowerSettingNotification(self.hwnd, CONSOLE_DISPLAY_STATE, 0)
        if display:
            resources.callback(USER.UnregisterPowerSettingNotification, display)
        else:
            print('Windows declined screen power notifications.', file=sys.stderr)
        subscription = USER.RegisterSuspendResumeNotification(self.hwnd, 0)
        if subscription:
            resources.callback(USER.UnregisterSuspendResumeNotification, subscription)
        else:
            print("Windows declined explicit suspend/resume registration for the workspace.", file=sys.stderr)

    def window_proc(self, hwnd, message, event, data):
        if message == con.WM_POWERBROADCAST:
            if event == POWER_SETTING_CHANGE and data:
                header = ctypes.string_at(data, 20)
                if header[:16] == CONSOLE_DISPLAY_STATE and int.from_bytes(header[16:], 'little') == 4:
                    self.screen_off = ctypes.c_uint32.from_address(data + 20).value == 0
            elif event == con.PBT_APMSUSPEND:
                self.suspended = True
            elif event == con.PBT_APMRESUMEAUTOMATIC or (self.suspended and event == con.PBT_APMRESUMESUSPEND):
                self.suspended = False
                self.resumed = True
            return 1
        return gui.DefWindowProc(hwnd, message, event, data)


def wait_for_stable_displays(output, identity, stop):
    previous = None
    deadline = time.monotonic() + 45
    while True:
        try:
            api.GetCursorPos()
            active = displays()
            groups = virtual_groups()
            virtual = {name for heads in groups.values() for name in heads}
            physical = active.keys() - virtual
            if not physical and stop is not None:
                deadline = time.monotonic() + 45
            present = (any(recovery.monitor_id(name) == identity for name in physical)
                       if identity else output in physical)
            observed = (active, groups) if present else None
            if observed is not None and observed == previous:
                return True
            previous = observed
        except pywintypes.error as error:
            previous = None
            if error.winerror in (5, 6):
                deadline = time.monotonic() + 45
        if time.monotonic() >= deadline:
            raise RuntimeError("The physical monitor did not stabilize after the display change. Reconnect it and restore the desktop.")
        if stop is None:
            time.sleep(.5)
        elif win32event.WaitForSingleObject(stop, 500) == win32event.WAIT_OBJECT_0:
            return False


def run_preview(devices, output, verify=False, settings=None, layout_notice=None, capacity=None,
                reopen=None, on_ready=None, window_workspace=None, stop_event=None, *, projector_exe=None):
    try:
        identity = recovery.monitor_id(output) if not verify else None
    except pywintypes.error:
        identity = None
    with ExitStack() as resources:
        result = _run_preview(resources, devices, output, verify, settings, layout_notice, capacity,
                            reopen, on_ready, window_workspace, stop_event, projector_exe=projector_exe)
    if result in ("resume-workspace", "recover-display"):
        if not wait_for_stable_displays(output, identity, stop_event or shutdown_event):
            return None
    return result


def _run_preview(resources, devices, output, verify, settings, layout_notice, capacity,
                 reopen, on_ready, window_workspace, stop_event, *, projector_exe):
    settings = settings or ms.load()
    profile = window_workspace.profile if window_workspace else ms.PATH
    hybrid_home = window_workspace.home if window_workspace else None
    stop_event = stop_event or shutdown_event
    capacity = len(devices) if capacity is None else capacity
    requested = None
    controls = tk.Tk()
    resources.callback(controls.destroy)
    controls.withdraw()
    power = None if verify else WorkspacePower(resources)
    controls.iconbitmap(default=str(WORKSPACE_ICON))
    controls.title("VRM workspace controls")
    controls.geometry("420x275+780+420")
    wallpaper_title = "VRM Wallpaper " + uuid.uuid4().hex
    from layout_preview import LayoutPreview
    channel = "Local\\VRMLayout-" + uuid.uuid4().hex
    watchdog = None if verify else ProjectionWatchdog(resources, channel + '-progress')
    settings_event = win32event.CreateEvent(None, False, False, channel + "-settings")
    resources.callback(settings_event.Close)
    restart_event = win32event.CreateEvent(None, False, False, channel + "-restart")
    resources.callback(restart_event.Close)
    ready_event = win32event.CreateEvent(None, True, False, channel + "-ready")
    resources.callback(ready_event.Close)
    bridge = LayoutPreview(channel)
    resources.callback(bridge.close)
    wallpaper_path = ms.PATH.with_name("live-wallpaper.json")
    saved_wallpaper = ms.load_preference(wallpaper_path, {})
    active_engine = None
    active_wallpaper = None
    wallpaper_deadline = 0
    next_wallpaper_sync = 0
    wallpaper_status = tk.StringVar()
    following_status = "Following the physical display’s Wallpaper Engine wallpaper."

    def locate_engine(path):
        if isinstance(path, str) and path and Path(path).is_file():
            return Path(path)
        return find_wallpaper_engine()

    def stop_wallpaper():
        nonlocal active_engine, active_wallpaper, wallpaper_deadline
        if active_engine is not None:
            try:
                subprocess.Popen([str(active_engine), "-control", "closeWallpaper", "-location", wallpaper_title])
            except OSError as error:
                print(f"Could not close the Wallpaper Engine window: {error}", file=sys.stderr)
        active_engine = None
        active_wallpaper = None
        wallpaper_deadline = 0
        wallpaper_status.set("")

    resources.callback(stop_wallpaper)

    def save_wallpaper(candidate):
        nonlocal saved_wallpaper
        try:
            ms.save(candidate, destination=wallpaper_path)
        except OSError as error:
            panel.prompt("Workspace background", str(error))
            return False
        saved_wallpaper = candidate
        return True

    def follow_wallpaper():
        engine = locate_engine(saved_wallpaper.get("engine"))
        if engine is None:
            wallpaper_status.set("Install and start Wallpaper Engine in Steam, then try again.")
            return
        if save_wallpaper({"engine": str(engine), "follow_display": True}):
            sync_wallpaper(time.monotonic())

    def tide_vault():
        if save_wallpaper({"scene": "tide-vault"}):
            stop_wallpaper()

    def sync_wallpaper(now):
        nonlocal next_wallpaper_sync
        next_wallpaper_sync = now + 2
        engine = locate_engine(saved_wallpaper.get("engine"))
        if engine is None:
            message = "Install and start Wallpaper Engine to follow the physical display."
        else:
            try:
                selected = display_wallpaper(engine, output)
            except (OSError, ValueError, AttributeError):
                message = "Waiting for Wallpaper Engine settings."
            else:
                if selected is not None:
                    if (engine, str(selected)) != (active_engine, active_wallpaper):
                        open_wallpaper(engine, str(selected))
                    elif not wallpaper_deadline:
                        if not gui.FindWindow(None, wallpaper_title):
                            open_wallpaper(engine, str(selected))
                        elif wallpaper_status.get() != following_status:
                            wallpaper_status.set(following_status)
                    return
                if active_engine is not None:
                    stop_wallpaper()
                message = "Set a wallpaper for the physical display in Wallpaper Engine."
        if wallpaper_status.get() != message:
            wallpaper_status.set(message)

    def choose_wallpaper():
        engine = locate_engine(saved_wallpaper.get("engine"))
        if not engine:
            selected = filedialog.askopenfilename(parent=controls, title="Locate your installed Wallpaper Engine",
                filetypes=[("Wallpaper Engine", "wallpaper64.exe wallpaper32.exe")])
            if not selected:
                return
            engine = Path(selected)
        selected = filedialog.askopenfilename(parent=controls, title="Choose a Wallpaper Engine wallpaper",
            initialdir=str(engine.parent / "projects"),
            filetypes=[("Wallpaper projects and media", "project.json *.pkg *.mp4 *.webm *.html")])
        if not selected:
            return
        if save_wallpaper({"engine": str(engine), "path": selected}):
            open_wallpaper(engine, selected)

    def open_wallpaper(engine, selected):
        nonlocal active_engine, active_wallpaper, wallpaper_deadline
        if not isinstance(selected, str) or not selected or not Path(selected).is_file():
            wallpaper_status.set("The saved wallpaper file is unavailable. Choose another wallpaper.")
            return
        if engine is None:
            wallpaper_status.set("Wallpaper Engine was not found. Select Wallpaper Engine to locate it.")
            return
        l, t, r, b = displays()[output]["Monitor"]
        width = min(1920, r-l)
        try:
            if active_engine is not None and active_engine != engine:
                stop_wallpaper()
            subprocess.Popen([str(engine), "-control", "openWallpaper", "-file", selected,
                "-playInWindow", wallpaper_title, "-borderless", "-width", str(width),
                "-height", str(round(width*(b-t)/(r-l))), "-x", str(l), "-y", str(t)])
        except OSError as error:
            wallpaper_status.set(f"Could not open the Wallpaper Engine wallpaper. {error}")
            return
        active_engine = engine
        active_wallpaper = selected
        wallpaper_deadline = time.monotonic() + 15
        wallpaper_status.set("Opening wallpaper…")
    pose = None
    child = None
    verification = None
    qualification = verify and bool(os.environ.get("VRM_QUALIFICATION_KIT"))
    verification_code = None
    render_log = None
    results = None
    close_requested = False
    def close():
        nonlocal close_requested
        if child is None or close_requested:
            return
        hwnd = gui.FindWindow(None, "VRM projector")
        if hwnd and win32process.GetWindowThreadProcessId(hwnd)[1] == child.pid:
            gui.PostMessage(hwnd, con.WM_CLOSE, 0, 0)
            # The window can disappear before the projector finishes writing its trace.
            close_requested = True
        elif child.poll() is None:
            child.terminate()
            close_requested = True
    def poll():
        nonlocal verification, verification_code, wallpaper_deadline, reopen, on_ready, requested, tutorial_pending
        if stop_event and win32event.WaitForSingleObject(stop_event, 0) == 0:
            if requested == "restart":
                requested = None
            close()
        elif power and (power.suspended or power.screen_off) and requested is None and not close_requested:
            watchdog.check(time.monotonic(), False)
            controls.after(200, poll)
            return
        elif power and power.resumed and requested is None and not close_requested:
            requested = "resume-workspace"
            controls.quit()
            return
        elif win32event.WaitForSingleObject(restart_event, 0) == 0 and requested is None and not close_requested:
            requested = "restart"
            close()
        if watchdog and requested is None and not close_requested and child.poll() is None:
            ready = win32event.WaitForSingleObject(ready_event, 0) == 0
            if stall := watchdog.check(time.monotonic(), ready):
                print(f'{time.strftime("%Y-%m-%d %H:%M:%S")}  Projection watchdog PID {child.pid}: '
                      f'{stall}; recovering {output}, sources={devices}', file=sys.stderr, flush=True)
                requested = 'recover-display'
                controls.quit()
                return
        if on_ready and win32event.WaitForSingleObject(ready_event, 0) == 0:
            callback, on_ready = on_ready, None
            try:
                if window_workspace:
                    window_workspace.ready(gui.FindWindow(None, "VRM projector"))
                callback()
            except OSError as error:
                controls.after_idle(report_layout_save_error, str(error))
        if not reopen and verification is None:
            sync_camera_visibility()
        now = time.monotonic()
        if controls.winfo_viewable() and active_page == performance_page:
            refresh_performance()
        if window_workspace and window_workspace.manager:
            main_label = (f"Windows primary display: {hybrid_home}" if hybrid_home else
                          f"Physical desktop shown in: {window_workspace.manager.main}")
            if main_status.get() != main_label:
                main_status.set(main_label)
            try:
                window_workspace.manager.foreground_changed()
            except pywintypes.error:
                pass  # Foreground window exited while the desktop was changing focus.
        if saved_wallpaper.get("follow_display") is True and now >= next_wallpaper_sync:
            sync_wallpaper(now)
        if wallpaper_deadline:
            hwnd = gui.FindWindow(None, wallpaper_title)
            if hwnd:
                gui.SetWindowPos(hwnd, con.HWND_BOTTOM, 0, 0, 0, 0,
                    con.SWP_NOACTIVATE | con.SWP_NOMOVE | con.SWP_NOSIZE)
                wallpaper_status.set(following_status
                    if saved_wallpaper.get("follow_display") is True else "Wallpaper Engine window open")
                wallpaper_deadline = 0
            elif now >= wallpaper_deadline:
                wallpaper_status.set("Start Wallpaper Engine in Steam, then choose the wallpaper again.")
                wallpaper_deadline = 0
        if verification is not None and verification.poll() is not None:
            verification_code = verification.returncode
            print(f"Verification exit {verification_code}. Results: {results.name}", flush=True)
            verification = None
            if qualification:
                close()
        if child.poll() is None:
            controls.after(200, poll)
            if reopen and win32event.WaitForSingleObject(ready_event, 0) == 0 and physical_controls(True):
                if reopen == "editor":
                    controls.after_idle(adjust)
                elif reopen in ms.ALL_ROLES:
                    controls.after_idle(adjust, reopen)
                else:
                    controls.after_idle(show_panel, gui.FindWindow(None, "VRM projector"))
                reopen = None
            elif (tutorial_pending and not reopen and not close_requested
                  and win32event.WaitForSingleObject(ready_event, 0) == 0 and show_settings(tutorial)):
                tutorial_pending = False
                try:
                    ms.save(True, destination=tutorial_path)
                except OSError as error:
                    print(f"Could not remember that the tutorial opened: {error}", file=sys.stderr)
        else:
            for popup in controls.winfo_children():
                if isinstance(popup, tk.Toplevel):
                    popup.destroy()
            controls.quit()

    def poll_settings():
        if child.poll() is not None:
            return
        if win32event.WaitForSingleObject(settings_event, 0) == 0:
            show_settings()
        controls.after(30, poll_settings)

    def background(pick):
        nonlocal saved_wallpaper
        path = filedialog.askopenfilename(parent=controls, title="Workspace background",
            filetypes=[("Pictures", "*.jpg *.jpeg *.png *.webp *.bmp *.tif *.tiff")]) if pick else None
        if pick and not path:
            return
        try:
            set_background(path)
            wallpaper_path.unlink(missing_ok=True)
            saved_wallpaper = {}
            stop_wallpaper()
        except (OSError, ValueError, ImportError) as error:
            panel.prompt("Workspace background", str(error))
    from tkinter import ttk
    ms.theme(controls)
    from glass_panel import Glass, show_prompt
    position_path = ms.PATH.with_name("settings-position.json")
    panel_offset = (40, 40)
    try:
        saved_position = json.loads(position_path.read_text(encoding="utf-8"))
        if (isinstance(saved_position, list) and len(saved_position) == 2
                and all(type(value) is int for value in saved_position)):
            panel_offset = tuple(saved_position)
    except (OSError, ValueError):
        pass

    def remember_position(x, y):
        nonlocal panel_offset
        l, t, _, _ = displays()[output]["Monitor"]
        panel_offset = (x-l, y-t)
        try:
            ms.save(panel_offset, destination=position_path)
        except OSError as error:
            print(f"Could not save workspace settings position: {error}", file=sys.stderr)

    editing_layout = False
    editing_request = 0
    input_transition = False

    def projector_window():
        hwnd = gui.FindWindow(None, "VRM projector")
        try:
            if child and hwnd and win32process.GetWindowThreadProcessId(hwnd)[1] == child.pid:
                return hwnd
        except pywintypes.error:
            pass
        return None

    def physical_controls(enable):
        nonlocal editing_request, input_transition
        hwnd = projector_window()
        if not hwnd or input_transition:
            return False
        editing_request += 1
        request = editing_request
        response = tk.IntVar(controls)
        deadline = time.monotonic() + 1.5

        def check():
            value = USER.GetPropW(hwnd, "VRM.EditingReply")
            if value and value // 2 == request:
                response.set(value & 1)
            elif child.poll() is not None or time.monotonic() >= deadline:
                response.set(0)
            else:
                controls.after(15, check)

        # Keep Tk's input queue responsive while the projector releases or reacquires the pointer.
        input_transition = True
        try:
            gui.PostMessage(hwnd, con.WM_APP + 0x52, int(enable), request)
            controls.after(0, check)
            controls.wait_variable(response)
            if not response.get() and enable and gui.IsWindow(hwnd):
                gui.PostMessage(hwnd, con.WM_APP + 0x52, 0, 0)
            return bool(response.get())
        except pywintypes.error:
            return False
        finally:
            input_transition = False

    def dismiss():
        if not physical_controls(False):
            return False
        panel.set_escape_hotkey(False)
        controls.withdraw()
        return True
    panel = Glass(controls, "Workspace settings", dismiss, remember_position)
    resources.callback(panel.set_escape_hotkey, False)

    def report_layout_save_error(message):
        if controls.winfo_viewable():
            run_action(lambda: panel.prompt("Save layout", message))
        else:
            area = displays()[output]["Monitor"]
            hwnd = gui.FindWindow(None, "VRM projector")
            show_prompt(controls, "Save layout", message, area, hwnd)

    def show_panel(hwnd, restore_focus=None):
        try:
            update_startup_button()
            ms.theme(controls)
            panel.viewport.configure(bg=ttk.Style(controls).lookup("TFrame", "background"))
            panel.refresh_material()
            area = displays()[output]["Monitor"]
            configure_navigation(area)
            refresh_performance()
            panel.show(area[0]+panel_offset[0], area[1]+panel_offset[1], area, hwnd)
            controls.after_idle(restore_focus.focus_set if restore_focus is not None else focus_section)
            panel.set_escape_hotkey(True)
        except Exception:
            dismiss()
            raise

    def show_settings(destination=None):
        if editing_layout or close_requested or requested is not None:
            return False
        if controls.winfo_viewable():
            if destination is None:
                controls.lift()
            return destination is None or active_page == destination
        if not physical_controls(True):
            return False
        if destination is not None:
            select_section(destination)
        panel.viewport.yview_moveto(0)
        show_panel(gui.FindWindow(None, "VRM projector"))
        return True
    camera_path = ms.PATH.with_name("camera-visibility.json")
    performance_path = ms.PATH.with_name("performance-settings.json")
    saved_performance = ms.load_preference(performance_path, {})
    fps_follow_active = saved_performance.get("follow_active",
        ms.load_preference(ms.PATH.with_name("fps-follow-active.json"), False)) is True
    center_fps_goal = saved_performance.get("center_goal",
        ms.load_preference(ms.PATH.with_name("center-fps-goal.json"), 0))
    if type(center_fps_goal) is not int or not 30 <= center_fps_goal <= 360:
        center_fps_goal = 0
    try:
        saved_camera = json.loads(camera_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved_camera = {}
    if not isinstance(saved_camera, dict):
        saved_camera = {}
    auto_hide = saved_camera.get("auto_hide") is True
    manual_reveal = saved_camera.get("manual_reveal") is True
    sent_camera = (0, UNKNOWN)
    camera_status_text = ""
    camera_status_by_presence = {
        PRESENT: f"Face detected. Hides after {AUTO_HIDE_DELAY_SECONDS} seconds out of view.",
        AWAY: "No face detected. Auto-hide pauses in Settings.",
        UNKNOWN: "Waiting for the camera to confirm presence.",
    }

    def sync_camera_visibility():
        nonlocal sent_camera, camera_status_text
        # WM_APP + 0x53 sends the mode (off, auto, manual) and the debounced camera state.
        mode = (2 if manual_reveal else 1) if auto_hide else 0
        if window_workspace and window_workspace.manager and window_workspace.manager.measuring():
            mode = 0
        state = (mode, bridge.presence() if mode else UNKNOWN)
        status = camera_status_by_presence[state[1]] if auto_hide else "Monitors stay visible until you hide them."
        if status != camera_status_text:
            camera_status.configure(text=status)
            camera_status_text = status
        if state == sent_camera:
            return
        hwnd = gui.FindWindow(None, "VRM projector")
        try:
            if hwnd and win32process.GetWindowThreadProcessId(hwnd)[1] == child.pid:
                gui.PostMessage(hwnd, con.WM_APP + 0x53, *state)
                sent_camera = state
        except pywintypes.error:
            pass  # The projector may be closing.

    def update_camera_controls():
        bridge.enable_presence(auto_hide)
        camera_enabled.set(auto_hide)
        reveal_choice.set(reveal_options[int(manual_reveal)])
        if auto_hide:
            reveal_row.grid()
        else:
            reveal_row.grid_remove()

    def set_camera_visibility(hide, manual):
        nonlocal auto_hide, manual_reveal
        try:
            ms.save({"auto_hide": hide, "manual_reveal": manual}, destination=camera_path)
        except OSError as error:
            update_camera_controls()
            panel.prompt("Camera auto-hide", str(error))
            return
        auto_hide, manual_reveal = hide, manual
        update_camera_controls()
        sync_camera_visibility()

    if window_workspace:
        from hand_gestures import (AIM_TARGETS, LEFT_HAND, RIGHT_HAND, LOADING, LOST, NEUTRAL,
                                   POINT, READY, UNAVAILABLE, AimFitError, calibration_point, fit_aim, map_aim)
        import numpy as np

        hand_path = ms.PATH.with_name("hand-gestures.json")
        aim_path = ms.PATH.with_name("hand-aim.json")
        aim_profiles = ms.load_preference(aim_path, {})
        camera = sys.argv[sys.argv.index("--camera") + 1] if "--camera" in sys.argv else "0"
        mirrored = "--mirrored-camera" in sys.argv
        aim_calibrations = {}
        hands_enabled = ms.load_preference(hand_path, False) is True
        hand_timer = None
        last_hand = None
        last_side = 0
        hand_resumed = 0.
        hand_labels = {
            LOADING: "Loading hand tracking. First use may take a moment.",
            READY: ("Point at an app until the dot turns blue. Pinch to grab, then point to drop. "
                    "Hold a fist to shrink the selected app or an open palm to expand it."),
            UNAVAILABLE: "Hand tracking is unavailable. It will retry automatically.",
        }

        def poll_hands():
            nonlocal hand_timer, last_hand, last_side, hand_resumed
            hand_timer = None
            if child is None or child.poll() is not None:
                return
            status, gesture, x, y, stamp, side, _, _ = bridge.hand() if hands_enabled else (0, 0, 0., 0., 0., 0, 0., 0.)
            label = hand_labels.get(status, "Waiting for the camera.") if hands_enabled else ""
            if hands_enabled and status == READY:
                if not aim_calibrations:
                    label = "Calibrate pointing with either hand to align the dot."
                elif len(aim_calibrations) == 1:
                    label = "You can use either hand. Calibrate the other hand for a closer fit."
            if hand_status.cget("text") != label:
                hand_status.configure(text=label)
            manager = window_workspace.manager
            now = time.monotonic()
            if controls.winfo_viewable() or editing_layout or requested is not None or reopen:
                hand_resumed = now
            if (status != READY or now - stamp > .3 or stamp <= hand_resumed
                    or manager.measuring()):
                gesture, x, y, stamp = 0, 0., 0., 0.
            elif gesture == POINT:
                calibration = aim_calibrations.get(side, next(iter(aim_calibrations.values()), None))
                x, y = map_aim(x, y, calibration, window_workspace.width, hand_aspect)
                if not (-.08 <= x <= 1.08 and -.08 <= y <= 1.08):
                    gesture, x, y = NEUTRAL, 0., 0.
            sample = (gesture, stamp)
            if manager.projector and sample != last_hand:
                try:
                    if gesture != LOST and last_side and side != last_side:
                        gui.PostMessage(manager.projector, 0x806c, LOST, 0)
                    last_side = side if gesture != LOST else 0
                    packed = round(max(0., min(1., x)) * 32767) | (round(max(0., min(1., y)) * 32767) << 16)
                    gui.PostMessage(manager.projector, 0x806c, gesture, packed)
                    last_hand = sample
                except pywintypes.error:
                    pass  # Projector may have closed.
            if hands_enabled:
                hand_timer = controls.after(25, poll_hands)

        def set_hands():
            nonlocal hands_enabled, hand_resumed
            try:
                ms.save(hand_enabled_choice.get(), destination=hand_path)
            except OSError as error:
                hand_enabled_choice.set(hands_enabled)
                panel.prompt("Hand gestures", str(error))
                return
            hands_enabled = hand_enabled_choice.get()
            hand_resumed = time.monotonic()
            bridge.enable_hand(hands_enabled)
            aim_button.configure(state="normal" if hands_enabled else "disabled")
            if hand_timer is not None:
                controls.after_cancel(hand_timer)
            poll_hands()

        def calibrate_aim():
            left, top, right, bottom = displays()[output]["Monitor"]
            width, height = right - left, bottom - top
            overlay = tk.Toplevel(controls)
            overlay.overrideredirect(True)
            overlay.attributes("-topmost", True)
            canvas = tk.Canvas(overlay, width=width, height=height, bg="#111820", highlightthickness=0)
            canvas.pack(fill="both", expand=True)
            overlay.update_idletasks()
            hwnd = gui.GetAncestor(overlay.winfo_id(), con.GA_ROOT)
            gui.SetWindowPos(hwnd, con.HWND_TOPMOST, left, top, width, height, con.SWP_SHOWWINDOW)
            overlay.focus_force()
            samples, batch = {}, {}
            target = 0
            started = last_stamp = 0.
            capturing = False
            chosen_side = 0
            hand_seen = False
            instructions = "Use either hand. Point at the target and press Space, then hold your aim. Esc cancels."
            font_size = max(13, height // 84)

            def draw(message):
                canvas.delete("all")
                x, y = AIM_TARGETS[target]
                x, y = x * width, y * height
                canvas.create_oval(x - 18, y - 18, x + 18, y + 18, outline="#70e8ff", width=3)
                canvas.create_line(x - 30, y, x + 30, y, fill="white", width=2)
                canvas.create_line(x, y - 30, x, y + 30, fill="white", width=2)
                canvas.create_text(width / 2, height * .95, text=message, fill="white",
                                   width=width * .85, font=("Segoe UI", font_size))

            def collect():
                nonlocal capturing, last_stamp, chosen_side, hand_seen, target
                status, pose, _, _, stamp, side, x, y = bridge.hand()
                now = time.monotonic()
                if status == READY and pose != LOST and side and stamp >= started and now - stamp < .35:
                    hand_seen = True
                if (status == READY and side and (not chosen_side or side == chosen_side)
                        and np.isfinite(x) and np.isfinite(y) and stamp >= started + .2
                        and stamp != last_stamp and now - stamp < .35):
                    batch.setdefault(side, []).append((x, y))
                    last_stamp = stamp
                best = chosen_side or max(batch, key=lambda hand: len(batch[hand]), default=0)
                points = batch.get(best, [])
                elapsed = now - started
                if elapsed < 1.2 or (elapsed < 2.8 and len(points) < 8):
                    overlay.after(35, collect)
                    return
                capturing = False
                midpoint = calibration_point(points)
                if midpoint is None:
                    if status == LOADING:
                        draw("The hand tracker is loading. Press Space when your hand is in view.")
                    elif status == UNAVAILABLE:
                        draw("Hand tracking will retry automatically. Press Space when it detects your hand again.")
                    elif hand_seen:
                        draw("Hand detected, but there were too few pointing samples. Extend your index finger and press Space.")
                    else:
                        draw("The camera lost your hand. Bring it into the webcam's view and press Space.")
                    return
                chosen_side = best
                samples[target] = midpoint
                if len(samples) < len(AIM_TARGETS):
                    target = next(index for index in range(len(AIM_TARGETS)) if index not in samples)
                    draw("Aim with the same hand, press Space, and hold until the target moves.")
                    return
                try:
                    fitted = fit_aim([samples[index] for index in range(len(AIM_TARGETS))])
                    key = f"{aim_key}:{chosen_side}"
                    ms.save({**aim_profiles, key: fitted}, destination=aim_path)
                except AimFitError as error:
                    if error.target is None:
                        samples.clear()
                        chosen_side = target = 0
                        draw(str(error))
                    else:
                        target = error.target
                        draw("Aim at this cross again and press Space. Your other targets were recorded.")
                    return
                except OSError as error:
                    draw(f"Could not save calibration. Press Space to retry. {error}")
                    return
                aim_profiles[key] = aim_calibrations[chosen_side] = fitted
                overlay.destroy()

            def start(_):
                nonlocal capturing, started, hand_seen
                if not capturing:
                    capturing = True
                    batch.clear()
                    hand_seen = False
                    started = time.monotonic()
                    draw("Hold your aim…")
                    overlay.after(35, collect)

            overlay.bind("<space>", start)
            overlay.bind("<Escape>", lambda _: overlay.destroy())
            draw(instructions)
            controls.wait_window(overlay)

    has_hinged_sides = any(role in devices for role in ("Left", "Right"))
    if has_hinged_sides:
        hinged = tk.BooleanVar(controls, value=settings["Center"].get("hinged_sides", False))
        def set_hinges():
            candidate = {**settings, "Center": {**settings["Center"], "hinged_sides": hinged.get()}}
            if hinged.get():
                for role in ("Left", "Right"):
                    if role in candidate and candidate[role].get("detached"):
                        candidate[role] = dict(candidate[role])
                        del candidate[role]["detached"]
            try:
                ms.save(candidate, destination=profile)
            except OSError as error:
                hinged.set(settings["Center"].get("hinged_sides", False))
                panel.prompt("Move sides with Center", str(error))
                return
            settings.update(candidate)
        def apply_hinges():
            set_hinges()
            refresh_layout_controls()
    def apply(candidate, roles, *, reopen=None):
        nonlocal requested
        if window_workspace:
            if hybrid_home and hybrid_home not in roles:
                raise ValueError("Choose a different virtual home before removing this zone.")
            native_keys = ("width", "height", "refresh_hz", "orientation")
            home_changed = hybrid_home and any(candidate[hybrid_home][k] != settings[hybrid_home][k]
                                               for k in native_keys)
            if devices.keys() != set(roles) or home_changed:
                requested = candidate, reopen
                close()
            else:
                ms.save(candidate, destination=profile)
                settings.update(candidate)
                manager = window_workspace.manager
                manager.layout(window_workspace.rects(settings, manager.bounds), manager.bounds)
            return
        rects = native_rects(candidate, roles)
        native_keys = ("width", "height", "refresh_hz", "desktop_x", "desktop_y")
        if (devices.keys() != set(roles) or native_rects(settings, devices) != rects or
                any(settings[r][k] != candidate[r][k] for r in roles for k in native_keys) or
                any(ms.desktop_orientation(settings[r]) != ms.desktop_orientation(candidate[r]) for r in roles)):
            requested = candidate, reopen
            close()
        else:
            ms.save(candidate)
            settings.update(candidate)

    def refresh_layout_controls():
        refresh_displays()
        if has_hinged_sides:
            hinged.set(settings["Center"].get("hinged_sides", False))
        if not verify:
            highlight_layout()

    def adjust(role="Center", tab=None):
        from physical_display import detect
        nonlocal editing_layout
        display_modes = {name: available_modes(name) for name in set(devices.values())}
        modes = {role: display_modes[name] for role,name in devices.items()}
        hwnd = gui.FindWindow(None, "VRM projector")
        if not child or not hwnd or requested is not None:
            return
        try:
            launcher = controls.focus_get()
            width = float(sys.argv[sys.argv.index("--screen-width")+1]) if "--screen-width" in sys.argv else .70
            area = displays()[output]["Monitor"]
            position = (area[0]+panel_offset[0], area[1]+panel_offset[1])
            editing_layout = True
            controls.withdraw()
            ms.edit(controls, settings, modes, lambda candidate: apply(candidate, devices),
                    width, area, bridge, position, hwnd, remember_position,
                    add_monitor=None if verify else add_monitor,
                    duplicate_monitor=None if verify else duplicate_monitor,
                    physical_display=detect(output, area, width),
                    remove_monitor=None if verify else remove_monitor, window_zones=bool(window_workspace),
                    initial_role=role, initial_tab=tab, source_actions=source_actions,
                    source_status=main_status if window_workspace else None, virtual_home=hybrid_home)
        finally:
            editing_layout = False
            if child.poll() is None and gui.IsWindow(hwnd) and requested is None:
                refresh_layout_controls()
                panel.use_panel_size()
                show_panel(hwnd, launcher)
            else:
                physical_controls(False)

    def add_monitor(editor_panel):
        if requested is not None or child.poll() is not None:
            return
        role = next((role for role in ms.ALL_ROLES[:capacity] if role not in devices), None)
        if role is None:
            editor_panel.prompt("Add zone" if window_workspace else "Add monitor",
                                "All nine zones are in use." if window_workspace else "There are no unused virtual monitor outputs.")
            return
        if window_workspace:
            change_monitors(editor_panel, "Add zone", role, enable=True)
            return
        if not editor_panel.prompt(
                "Add monitor",
                "Adding more monitors could lower frame rates. VRM will briefly restart the projection. "
                "Apply your layout first to keep any edits.",
                confirm="Add monitor"):
            return
        change_monitors(editor_panel, "Add monitor", role, enable=True)

    def duplicate_monitor(editor_panel, draft, source, screen_width, eye):
        if requested is not None or child.poll() is not None:
            return
        title = "Duplicate zone" if window_workspace else "Duplicate monitor"
        role = next((r for r in ms.ALL_ROLES[:capacity] if r not in devices), None)
        if role is None:
            editor_panel.prompt(title, "All nine zones are in use." if window_workspace else
                                "There are no unused virtual monitor outputs.")
            return
        if not editor_panel.prompt(title, f"Apply the current layout and create a copy of {source}? "
                                   "VRM will briefly restart the projection and select the copy.", confirm=title):
            return
        visible = {r: draft[r] for r in devices}
        pane = ms.duplicate_pane(visible, source, role, screen_width, eye)
        change_monitors(editor_panel, title, role, enable=True, draft={**draft, role: pane}, reopen=role)

    def remove_monitor(editor_panel, role):
        if role == "Center" or role not in devices or requested is not None or child.poll() is not None:
            return
        if role == hybrid_home:
            editor_panel.prompt("Remove zone", "Choose a different virtual home before removing this zone.")
            return
        label = f"Remove {role}"
        if not editor_panel.prompt(
                label, "The assigned app will return to its original position." if window_workspace else
                       "Windows will move any open apps on this monitor to another display. "
                       "VRM will briefly restart the projection. Apply your layout first to keep any edits.",
                confirm=label):
            return
        change_monitors(editor_panel, label, role, enable=False)

    def change_monitors(editor_panel, title, role, *, enable, draft=None, reopen="editor"):
        if requested is not None or child.poll() is not None:
            return
        active = set(devices)
        if enable:
            active.add(role)
        else:
            active.remove(role)
        candidate = {**ms.defaults((role,)), **(settings if draft is None else draft)}
        for name in ms.ALL_ROLES[:capacity]:
            if name in candidate and (name in active) != candidate[name].get("enabled", True):
                candidate[name] = {**candidate[name], "enabled": name in active}
        try:
            apply(candidate, active_roles(candidate, capacity), reopen=reopen)
        except ValueError as error:
            editor_panel.prompt(title, str(error))

    gap = panel.px(6)
    tutorial = "Help & recovery"
    tutorial_path = ms.PATH.with_name("quick-tutorial-shown.json")
    tutorial_pending = not verify and not ms.load_preference(tutorial_path, False)
    displays_page = "Displays"
    performance_page = "Performance"
    section_path = ms.PATH.with_name("settings-section.json")
    active_page = remembered_page(ms.load_preference(section_path, displays_page))
    if layout_notice:
        active_page = displays_page
    panel.use_panel_size()
    workspace_mode = "Hybrid" if hybrid_home else "Window" if window_workspace else "Monitor"
    panel.itemconfigure(panel.title, text=f"Settings   ·   {workspace_mode} mode")
    controls.title(f"VRM Settings — {workspace_mode} mode")
    pages = {name: ttk.Frame(panel.body) for name in SECTIONS}
    for page in pages.values():
        page.columnconfigure(0, weight=1)
    tabs = {displays_page: "Displays", "Tracking & input": "Tracking", "General": "Options"}
    parents = {"Saved layouts": displays_page, "Manual viewer position": "Tracking & input",
               performance_page: "General", "Appearance": "General", tutorial: displays_page}
    navigation = ttk.Frame(panel.scroll_area, padding=gap)
    navigation.grid(row=0, column=0, columnspan=3, sticky="ew")
    tab_buttons = {}
    for index, (destination, label) in enumerate(tabs.items()):
        navigation.columnconfigure(index, weight=1, uniform="tabs")
        button = ttk.Button(navigation, text=label, command=lambda name=destination: select_section(name))
        button.grid(row=0, column=index, sticky="ew", padx=gap // 2)
        tab_buttons[destination] = button
    back = ttk.Button(navigation, text="Back", style="Nav.TButton", command=lambda: select_section(parents[active_page]))
    back.grid(row=0, column=0, columnspan=3, sticky="ew")

    def select_section(name):
        nonlocal active_page
        if name != active_page:
            pages[active_page].grid_remove()
            active_page = name
            pages[name].grid(row=0, column=0, sticky="ew")
            try:
                ms.save(name, destination=section_path)
            except OSError as error:
                print(f"Could not remember settings section: {error}", file=sys.stderr)
        if name in tabs:
            back.grid_remove()
            for destination, button in tab_buttons.items():
                button.configure(style="Selected.Nav.TButton" if destination == name else "Nav.TButton")
                button.grid()
        else:
            for button in tab_buttons.values():
                button.grid_remove()
            back.configure(text=f"<  {tabs[parents[name]]}    /    {name}")
            back.grid()
        refresh_performance()
        panel.resize_to_content()
        panel.viewport.yview_moveto(0)
        focus_section()

    def configure_navigation(area):
        tight = area[2] - area[0] < panel.px(390)
        panel.itemconfigure(panel.title, text=f"Settings - {workspace_mode}" if tight else
                            f"Settings   \u00b7   {workspace_mode} mode",
                            font=("Segoe UI", 13 if tight else 15, "bold"))

    def focus_section():
        if controls.winfo_viewable():
            tab_buttons.get(active_page, back).focus_set()

    def section(destination, title):
        frame = ttk.Frame(pages[destination])
        frame.grid(sticky="ew", pady=(0, gap * 2))
        frame.columnconfigure(0, weight=1)
        if title:
            ttk.Label(frame, text=title, style="Section.TLabel").grid(sticky="w", pady=(0, gap))
        return frame

    def run_action(command):
        # Let file pickers, confirmations and the layout editor handle Escape while they are open.
        panel.set_escape_hotkey(False)
        try:
            command()
        finally:
            if controls.winfo_viewable() and child.poll() is None and requested is None:
                panel.set_escape_hotkey(True)

    widgets = SettingsWidgets(panel, run_action)
    hint, action, switch, action_row = widgets.hint, widgets.action, widgets.switch, widgets.action_row

    def recenter():
        win32event.SetEvent(bridge.recenter)

    tracking = section("Tracking & input", "Head tracking")
    action(tracking, "Recenter", recenter)
    action_row(tracking, (("Head movement", lambda: adjust("Center", "Tracking")),
                          ("Manual position", lambda: select_section("Manual viewer position"))))
    def set_manual_viewer(eye):
        candidate = {role: dict(pane) for role, pane in settings.items()}
        center = candidate["Center"]
        if eye is None:
            center.pop("static_eye", None)
            center.pop("manual_eye", None)
        else:
            center.update(static_eye=eye, manual_eye=True)
        ms.save(candidate, destination=profile)
        settings.update(candidate)
        refresh_displays()

    build_manual_viewer(section("Manual viewer position", None), widgets, settings,
                        set_manual_viewer, lambda: set_manual_viewer(None))
    options = section("General", None)
    action_row(options, (("Appearance", lambda: select_section("Appearance")),
                         ("Performance", lambda: select_section(performance_page))))
    if not verify:
        def switch_to_windows():
            nonlocal requested
            if hybrid_home:
                from window_zones import WindowModeChange
                requested = WindowModeChange("window", window_workspace)
            else:
                requested = "window"
            close()
        if window_workspace:
            def switch_to_monitors():
                nonlocal requested
                requested = "monitor"
                close()
            mode = section("General", "Workspace mode")
            if hybrid_home:
                action(mode, "Switch to Window mode", switch_to_windows)
            action(mode, "Switch to Monitor mode", switch_to_monitors)
        else:
            mode = section("General", "Workspace mode")
            action(mode, "Switch to Window mode", switch_to_windows)
        hint(mode, "Switching modes can rearrange Windows desktops and open apps.")
    if layout_notice:
        for destination in (displays_page, tutorial):
            notice = ttk.Label(pages[destination], text=layout_notice, style="Status.TLabel")
            panel.wrap(notice)
            notice.grid(sticky="ew", pady=(0, gap * 2))

    monitors = section(displays_page, None)
    screen_width = float(sys.argv[sys.argv.index("--screen-width")+1]) if "--screen-width" in sys.argv else .70
    refresh_displays = build_display_picker(monitors, widgets, settings, devices, screen_width, adjust,
                                            bool(window_workspace), hybrid_home)
    if not verify:
        action(monitors, "Saved layouts", lambda: select_section("Saved layouts"))
    source_actions = []
    if window_workspace:
        main_status = tk.StringVar(controls)
        ttk.Label(monitors, textvariable=main_status, style="Status.TLabel").grid(sticky="w", pady=(0, gap))
        if not hybrid_home:
            source_actions.append(("Show physical desktop in this zone",
                                   lambda role: window_workspace.manager.set_main(role),
                                   lambda role: role != window_workspace.manager.main))

        def use_virtual_home(role):
            from window_zones import WindowModeChange
            nonlocal requested
            if role in devices and role != hybrid_home:
                requested = WindowModeChange("hybrid", window_workspace, role)
                close()

        def choose_zone_window(role):
            if dismiss():
                window_workspace.manager.choose_window(role)

        source_actions.extend((
            ("Place a window…", choose_zone_window, lambda role: role != window_workspace.manager.main),
            ("Change virtual home" if hybrid_home else "Switch to Hybrid using this zone",
             use_virtual_home, lambda role: role != hybrid_home),
        ))
        def import_monitor_layout():
            candidate = ms.load()
            apply(candidate, active_roles(candidate, capacity), reopen="settings")
            refresh_layout_controls()
        action(monitors, "Import monitor layout", import_monitor_layout)
    if has_hinged_sides:
        switch(monitors, "Move sides with Center", hinged, apply_hinges)

    if not verify:
        def apply_saved_layout(layout):
            if requested is not None or child.poll() is not None:
                return
            if any(role not in ms.ALL_ROLES[:capacity] for role in layout):
                panel.prompt("Switch layout", "This layout needs virtual monitor outputs that are unavailable.")
                return
            if layout == ms.layout_snapshot(settings, devices):
                return
            try:
                apply(ms.restore_layout(settings, layout), layout, reopen="settings")
            except (ValueError, OSError) as error:
                panel.prompt("Switch layout", str(error))
                return
            refresh_layout_controls()

        highlight_layout = build_saved_layouts(
            section("Saved layouts", None), widgets, screen_width,
            lambda: ms.layout_snapshot(settings, devices), apply_saved_layout)

    visibility = section("Tracking & input", "Camera visibility")
    camera_enabled = tk.BooleanVar(controls, auto_hide)
    switch(visibility, "Camera auto-hide", camera_enabled,
           lambda: set_camera_visibility(camera_enabled.get(), manual_reveal))
    reveal_options = ("When I return", "Any key or click")
    reveal_choice = tk.StringVar(controls)
    reveal_row = ttk.Frame(visibility)
    reveal_row.grid(sticky="ew", pady=(0, gap))
    reveal_row.columnconfigure(1, weight=1)
    ttk.Label(reveal_row, text="Show again").grid(row=0, column=0, padx=(0, gap))
    reveal_selector = ttk.Combobox(reveal_row, values=reveal_options, textvariable=reveal_choice, state="readonly")
    reveal_selector.grid(row=0, column=1, sticky="ew")
    reveal_selector.bind("<<ComboboxSelected>>", lambda _: run_action(
        lambda: set_camera_visibility(auto_hide, reveal_choice.get() == reveal_options[1])))
    camera_status = ttk.Label(visibility, style="Status.TLabel")
    panel.wrap(camera_status)
    camera_status.grid(sticky="ew")
    update_camera_controls()

    def display_mode_text(name):
        try:
            mode = api.EnumDisplaySettings(name, -1)
            return f"{mode.PelsWidth} × {mode.PelsHeight} at {mode.DisplayFrequency} Hz"
        except pywintypes.error:
            return "Mode unavailable"

    display_section = section(performance_page, "Output & refresh")
    physical_status = ttk.Label(display_section, text=f"Physical output · {display_mode_text(output)}",
                                style="Status.TLabel")
    panel.wrap(physical_status)
    physical_status.grid(sticky="w", pady=(0, gap))
    if not window_workspace:
        refresh_path = ms.PATH.with_name("high-refresh.json")
        high_refresh = tk.BooleanVar(controls, ms.load_preference(refresh_path, {}).get("enabled") is True)

        def save_refresh():
            try:
                ms.save({"enabled": high_refresh.get()}, destination=refresh_path)
            except OSError as error:
                high_refresh.set(ms.load_preference(refresh_path, {}).get("enabled") is True)
                panel.prompt(HIGH_REFRESH_LABEL, str(error))

        switch(display_section, HIGH_REFRESH_LABEL, high_refresh, save_refresh)
        hint(display_section, "Up to 165 Hz. Applies next time you enter Monitor mode.")

    overlay = section(performance_page, "On-screen display")
    overlay_visible = tk.BooleanVar(controls)

    def set_overlay():
        hwnd = projector_window()
        if hwnd:
            try:
                gui.PostMessage(hwnd, 0x8076, 3 if overlay_visible.get() else 2, 0)
            except pywintypes.error as error:
                refresh_performance()
                panel.prompt("FPS overlay", str(error))
        else:
            refresh_performance()

    overlay_switch = switch(overlay, "Show FPS overlay", overlay_visible, set_overlay)
    overlay_switch.state(["disabled"])
    priority_roles = ["Center", *(role for role in devices if role != "Center")]
    last_performance = None
    fps_overlay_visible = None

    def refresh_performance():
        nonlocal fps_overlay_visible, last_performance
        if active_page != performance_page:
            return
        hwnd = projector_window()
        visible = USER.GetPropW(hwnd, "VRM.FpsVisible") if hwnd else None
        if overlay_visible.get() != (visible == 2):
            overlay_visible.set(visible == 2)
        if visible != fps_overlay_visible:
            fps_overlay_visible = visible
            overlay_switch.state(["!disabled" if visible else "disabled"])
        if not window_workspace:
            packed = USER.GetPropW(hwnd, "VRM.PerformanceStatus") if hwnd else None
            status = (center_fps_goal, packed)
            if status != last_performance:
                last_performance = status
                index = (packed >> 16) - 1 if packed else -1
                effective = packed & 0xffff if packed else 0
                role = priority_roles[index] if 0 <= index < len(priority_roles) else "Waiting for projector"
                priority_status.set("Off" if not center_fps_goal else
                                    f"{role} · {effective} FPS" if effective else role)

    if not window_workspace:
        performance = section(performance_page, "Display priority")
        display_section.grid_configure(row=1)
        overlay.grid_configure(row=2)
        performance.grid_configure(row=0)
        choices = ("Off", "Center monitor", "Active app")
        priority_choice = tk.StringVar(controls, choices[1 + int(fps_follow_active)] if center_fps_goal else "Off")
        selector = ttk.Combobox(performance, state="readonly", values=choices, textvariable=priority_choice)
        selector.grid(sticky="ew")
        details = ttk.Frame(performance)
        details.grid(sticky="ew", pady=(gap, 0))
        details.columnconfigure(0, weight=1)
        goal_row = ttk.Frame(details)
        goal_row.grid(sticky="w")
        ttk.Label(goal_row, text="Center FPS goal (optional)").pack(side="left", padx=(0, gap))
        goal_entry = ttk.Entry(goal_row, width=6)
        if center_fps_goal and not saved_performance.get("auto_goal"):
            goal_entry.insert(0, str(center_fps_goal))
        goal_entry.pack(side="left")
        hint(details, "Leave blank to use Center's refresh rate, up to 360 FPS. An active side monitor uses its own refresh rate.")
        priority_status = tk.StringVar(controls)
        target_row = ttk.Frame(details)
        target_row.grid(sticky="w", pady=(gap, 0))
        ttk.Label(target_row, text="Current target").pack(side="left", padx=(0, gap))
        ttk.Label(target_row, textvariable=priority_status).pack(side="left")

        def update_priority_fields(event=None):
            if priority_choice.get() == "Off":
                details.grid_remove()
            else:
                details.grid()
            if event is not None:
                panel.resize_to_content()

        selector.bind("<<ComboboxSelected>>", update_priority_fields)
        update_priority_fields()

        def apply_performance():
            nonlocal center_fps_goal, fps_follow_active, last_performance
            try:
                enabled = priority_choice.get() != "Off"
                raw_goal = goal_entry.get().strip()
                goal = int(raw_goal or 360) if enabled else 0
                follow = priority_choice.get() == "Active app"
                if enabled and not 30 <= goal <= 360:
                    raise ValueError()
                ms.save({"center_goal": goal, "follow_active": follow, "auto_goal": enabled and not raw_goal},
                        destination=performance_path)
            except ValueError:
                panel.prompt("Priority FPS goal", "Enter a whole number from 30 to 360 FPS.")
                goal_entry.focus_set()
                return
            except OSError as error:
                panel.prompt("Performance settings", str(error))
                return
            center_fps_goal = goal
            fps_follow_active = follow
            last_performance = None
            try:
                if not (hwnd := projector_window()):
                    raise OSError("The projector is unavailable.")
                gui.PostMessage(hwnd, 0x8074, goal, int(fps_follow_active))
            except (OSError, pywintypes.error):
                panel.prompt("Performance settings", "Settings were saved. Restart the workspace to apply them.")
            refresh_performance()

        performance_apply = ttk.Button(performance, text="Apply priority", style="Apply.TButton",
                                       command=lambda: run_action(apply_performance))
        performance_apply.grid(row=2, column=0, sticky="w", pady=(gap, 0))

    if window_workspace:
        gestures = section("Tracking & input", "Hand gestures")
        hand_enabled_choice = tk.BooleanVar(controls, hands_enabled)
        switch(gestures, "Enable hand gestures", hand_enabled_choice, set_hands)
        aim_button = action(gestures, "Calibrate pointing", calibrate_aim)
        aim_button.configure(state="normal" if hands_enabled else "disabled")
        hint(gestures, "If the pointer misses where you aim, turn on gestures and use Calibrate pointing.")
        hand_status = ttk.Label(gestures, style="Status.TLabel")
        panel.wrap(hand_status)
        hand_status.grid(sticky="ew")

    theme_section = section("Appearance", "Theme")
    theme_path = ms.PATH.with_name("workspace-theme.json")
    theme_choice = tk.StringVar(controls, ms.workspace_theme())

    def change_theme():
        try:
            ms.save(theme_choice.get(), destination=theme_path)
        except OSError as error:
            theme_choice.set(ms.workspace_theme())
            panel.prompt("Theme", str(error))
            return
        panel.refresh_material()

    for label in ("Dark Glass", "Solid Dark"):
        ttk.Radiobutton(theme_section, text=label, value=label, variable=theme_choice,
                        command=lambda: run_action(change_theme)).grid(sticky="w", pady=(0, gap))
    hint(theme_section, "Dark Glass tints the panel edges from the desktop. Solid Dark uses a fixed dark surface.")

    wallpaper = section("Appearance", "Background")
    background_source = tk.StringVar(controls)
    ttk.Label(wallpaper, textvariable=background_source).grid(sticky="w", pady=(0, gap))
    action(wallpaper, "Tide Vault 3D", tide_vault)
    action(wallpaper, "Follow Wallpaper Engine", follow_wallpaper)
    hint(wallpaper, "Follow uses the wallpaper already set for your physical display. Wallpaper Engine… lets you pick a specific wallpaper.")
    action_row(wallpaper, (
        ("Picture…", lambda: background(True)), ("Wallpaper Engine…", choose_wallpaper),
        ("Black", lambda: background(False)),
    ))
    status = ttk.Label(wallpaper, style="Status.TLabel")
    panel.wrap(status)
    status.grid(sticky="ew", pady=(gap, 0))
    status.grid_remove()

    def show_wallpaper_status(*_):
        source = ("Tide Vault 3D" if saved_wallpaper.get("scene") == "tide-vault" else
                  "Wallpaper Engine" if saved_wallpaper.get("path") or saved_wallpaper.get("follow_display") else
                  "Picture" if (ms.PATH.parent / "background.png").is_file() else "Black")
        background_source.set(f"Active background   {source}")
        text = wallpaper_status.get()
        if text:
            status.configure(text=text)
            status.grid()
            if controls.winfo_viewable():
                status.update_idletasks()
                panel.update_scroll()
                panel.reveal(status)
        else:
            status.grid_remove()

    wallpaper_status.trace_add("write", show_wallpaper_status)
    show_wallpaper_status()

    import windows_startup

    def update_startup_button():
        try:
            startup_enabled.set(windows_startup.enabled())
        except (OSError, pywintypes.error, pywintypes.com_error) as error:
            print(f"Could not read VRM sign-in task: {error}", file=sys.stderr)
            startup_switch.state(["disabled"])
        else:
            startup_switch.state(["!disabled"])

    def set_startup():
        try:
            windows_startup.set_enabled(startup_enabled.get())
        except (OSError, pywintypes.error, pywintypes.com_error) as error:
            panel.prompt("Start with Windows", str(error))
        update_startup_button()

    startup = section("General", "Startup")
    startup_enabled = tk.BooleanVar(controls)
    startup_switch = switch(startup, "Start with Windows", startup_enabled, set_startup)
    update_startup_button()

    panel.footer.columnconfigure(0, weight=1)
    ttk.Button(panel.footer, text="Help", command=lambda: select_section(tutorial)).grid(
        row=0, column=0, sticky="e", padx=gap)
    ttk.Button(panel.footer, text="Close", command=dismiss).grid(row=0, column=1)

    def open_logs():
        folder = ms.PATH.parent / "logs"
        try:
            folder.mkdir(exist_ok=True, parents=True)
            os.startfile(folder)
        except OSError as error:
            panel.prompt("Session logs", str(error))

    build_tutorial(section, widgets, tutorial, window_mode=bool(window_workspace), hybrid_home=hybrid_home,
                   single_pane=len(devices) == 1, verify=verify, recenter=recenter, adjust=adjust)
    recovery_section = section(tutorial, "Desktop recovery")
    if not window_workspace and not verify:
        physical_primary = tk.BooleanVar(controls, bool(displays().get(output, {}).get("Flags", 0) & 1))

        def change_primary():
            nonlocal requested
            requested = "physical-primary" if physical_primary.get() else "center-primary"
            close()

        switch(recovery_section, "Keep physical display primary for UAC", physical_primary, change_primary)
        hint(recovery_section, "For missing administrator prompts. Briefly restarts projection. The taskbar and some games may move to the physical display. While enabled, Ctrl+Alt+F8 opens Settings.")
    recovery_hint = ttk.Label(recovery_section, text="Restore physical desktop closes the workspace and returns Windows to its prior display layout.",
                              style="Status.TLabel")
    panel.wrap(recovery_hint)
    recovery_hint.grid(sticky="ew", pady=(0, gap))
    action(recovery_section, "Restore physical desktop", close)

    support = section(tutorial, "Troubleshooting")
    hint(support, "If a monitor disappears after wake, let Windows reconnect it. If the layout is still missing, restore the physical desktop and reopen VRM.")
    action(support, "Open session logs", open_logs)
    hint(section(tutorial, "Shortcuts"), "Escape closes settings or cancels layout edits. Ctrl+Alt+F12 closes the workspace.")

    pages[active_page].grid(row=0, column=0, sticky="ew")
    select_section(active_page)
    controls.protocol("WM_DELETE_WINDOW", dismiss)
    if layout_notice and not tutorial_pending:
        controls.after(1200,show_settings)
    try:
        desktop_aspect = 0
        if window_workspace:
            output_rect = displays()[output]["Monitor"]
            hand_width, hand_height = output_rect[2] - output_rect[0], output_rect[3] - output_rect[1]
            hand_aspect = hand_width / hand_height
            aim_key = f"{camera}:{mirrored}:{output}:{hand_width}x{hand_height}"
            for side in (LEFT_HAND, RIGHT_HAND):
                saved_aim = aim_profiles.get(f"{aim_key}:{side}", aim_profiles.get(aim_key))
                if isinstance(saved_aim, list) and len(saved_aim) == 3 and all(
                    isinstance(row, list) and len(row) == 2 and all(type(n) in (int, float) and np.isfinite(n) for n in row)
                    for row in saved_aim
                ):
                    aim_calibrations[side] = saved_aim
            window_workspace.attach(controls, settings, output_rect, wallpaper_title)
            bridge.enable_hand(hands_enabled)
            desktop = displays()[devices[hybrid_home]]["Monitor"] if hybrid_home else output_rect
            desktop_aspect = (desktop[2]-desktop[0]) / (desktop[3]-desktop[1])
        pose = subprocess.Popen([str(Path(sys.executable).with_name("python.exe")), "-EsBu", str(HERE/"preview.py"),
                                 "--stream-pose", *sys.argv[1:]], stdout=subprocess.PIPE,
                                stderr=sys.stderr, creationflags=subprocess.CREATE_NO_WINDOW,
                                env={**os.environ, "VRM_POSE_HOST_PID": str(os.getpid()), "VRM_LAYOUT_PREVIEW": channel, "VRM_START_LAYOUT": json.dumps(settings),
                                     "VRM_START_LAYOUT_STAMP": str(profile.stat().st_mtime_ns if profile.exists() else 0),
                                     "VRM_POSE_PROFILE": str(profile), "VRM_SCENE_POSE": "1",
                                     "VRM_SCENE_OUTPUT": output,
                                     "VRM_WINDOW_HANDS": "1" if window_workspace else "0",
                                     "VRM_DESKTOP_ZONE_ASPECT": str(desktop_aspect),
                                     "VRM_FIXED_HOME_ZONE": hybrid_home or "",
                                     "VRM_ACTIVE_ROLES": ",".join(devices)})
        exe = projector_exe or projector_path()
        center = devices["Center"]
        display_args = ["--source", center.split("DISPLAY")[-1]]
        secondary = [name.split("DISPLAY")[-1] for role, name in devices.items() if role != "Center"]
        if secondary:
            display_args += ["--extra-sources", ",".join(secondary)]
        if window_workspace:
            display_args = ["--window-zones", str(len(devices))]
            if hybrid_home:
                display_args += ["--source", devices[hybrid_home].split("DISPLAY")[-1]]
        if verify:
            sides = [name for role, name in devices.items() if role != "Center"]
            directory = (ms.PATH.parent / "measurements" if os.environ.get("VRM_QUALIFICATION_KIT")
                         else HERE.parents[1] / "bin/measurements")
            directory.mkdir(parents=True, exist_ok=True)
            run = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
            render_log = (directory / f"{run}-projector.log").open("w", encoding="utf-8")
            results = (directory / f"{run}-verification.log").open("w", encoding="utf-8")
            print(f"Benchmark results: {results.name}", flush=True)
        child = subprocess.Popen([str(exe), "--tracked", "--output", output.split("DISPLAY")[-1],
                                  *display_args],
                                 creationflags=subprocess.CREATE_NO_WINDOW,
                                 stdin=pose.stdout, stdout=render_log or sys.stdout,
                                 env={**os.environ, "VRM_WALLPAPER_WINDOW": wallpaper_title, "VRM_WORKSPACE_HOST_PID": str(os.getpid()),
                                      "VRM_REBUILD_ON_WAKE": "1" if power else "0",
                                      "VRM_SDR_SOURCES": ",".join(dict.fromkeys(name for name in devices.values() if name != output)),
                                      "VRM_CENTER_FPS_GOAL": str(center_fps_goal), "VRM_SCENE_POSE": "1",
                                      "VRM_FPS_FOLLOW_ACTIVE": str(int(fps_follow_active)),
                                      "VRM_ACTIVE_ROLES": ",".join(devices),
                                      "VRM_MANUAL_DESKTOP_POSITIONS": ",".join(name for role, name in devices.items()
                                          if settings[role]["desktop_x"] is not None or settings[role]["desktop_y"] is not None),
                                      "VRM_WINDOW_MONITORS": "" if verify or window_workspace else json.dumps(devices),
                                      "VRM_ZONE_HOST": str(window_workspace.manager.hwnd) if window_workspace else "0",
                                      "VRM_HOME_ZONE_INDEX": str(list(devices).index(hybrid_home)) if hybrid_home else "0",
                                      "VRM_SETTINGS_EVENT": channel + "-settings",
                                      "VRM_RESTART_EVENT": channel + "-restart",
                                      "VRM_PROGRESS_MAP": channel + "-progress" if watchdog else "",
                                      "VRM_RECENTER_EVENT": channel + "-recenter",
                                      "VRM_WORKSPACE_READY_EVENT": channel + "-ready"},
                                 stderr=subprocess.STDOUT if render_log else sys.stderr)
        pose.stdout.close()
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  Projector PID {child.pid}, "
              f"pose tracker PID {pose.pid}, output {output}, sources {devices}", flush=True)
        if saved_wallpaper.get("follow_display") is True:
            sync_wallpaper(time.monotonic())
        elif saved_wallpaper.get("path"):
            open_wallpaper(locate_engine(saved_wallpaper.get("engine")), saved_wallpaper.get("path"))
        if verify:
            script = Path(os.environ.get("VRM_QUALIFICATION_KIT", HERE.parents[1] / "benchmarks/desktop")) / "verify.py"
            points = []
            import preview
            layout = {role: settings[role] for role in devices}
            screen_width = float(sys.argv[sys.argv.index("--screen-width")+1]) if "--screen-width" in sys.argv else .70
            mode = api.EnumDisplaySettings(output, -1)
            geometry = preview.workspace_world(layout, screen_width, preview.NEUTRAL)
            for role in layout:
                pivot = preview.project(preview.surface_midpoint(geometry[role]), screen_width)[0]
                points.extend([str(round(pivot[0] * mode.PelsWidth / preview.VIEW_WIDTH)),
                               str(round(pivot[1] * mode.PelsHeight / preview.VIEW_HEIGHT))])
            qualification_floor = os.environ.get("VRM_QUALIFICATION_CENTER_FLOOR")
            verification = subprocess.Popen([sys.executable, "-Bu", str(script), render_log.name,
                center, output, "--projector-pid", str(child.pid),
                "--target-hz", os.environ.get("VRM_QUALIFICATION_HZ", "165"),
                *(["--center-floor-fps", qualification_floor] if qualification_floor else []),
                *(["--source-only"] if os.environ.get("VRM_BENCH_SOURCE_ONLY") == "1" else []),
                *(["--sides", *sides] if sides else []), "--pane-points", *points],
                env={**os.environ, "VRM_BENCH_MODULES": str(HERE), "VRM_BENCH_POSE_CHANNEL": channel,
                     "VRM_START_LAYOUT": json.dumps(layout), "VRM_BENCH_SCREEN_WIDTH": str(screen_width)},
                stdout=results, stderr=subprocess.STDOUT)
        poll()
        if window_workspace and hands_enabled:
            poll_hands()
        controls.after(0, poll_settings)
        if child.poll() is None and requested not in ("resume-workspace", "recover-display"):
            controls.mainloop()
        # Tk can exit before the renderer (for example after a UI shutdown).
        # Do not block recovery indefinitely waiting for a still-running child.
        _stop_projector(child, close)
        if requested in ("resume-workspace", "recover-display"):
            if stop_event and win32event.WaitForSingleObject(stop_event, 0) == 0:
                return None
            return requested
        if exit_code := child.wait():
            pose_code = pose.poll()
            print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  Projector exited with code {child.returncode}, "
                  f"pose tracker status: {pose_code if pose_code is not None else 'running'}",
                  file=sys.stderr, flush=True)
            if not verify and close_requested:
                return requested
            if exit_code == PROJECTOR_RESTART_EXIT_CODE and not verify:
                if stop_event and win32event.WaitForSingleObject(stop_event, 0) == 0:
                    return None
                if requested is None and not close_requested:
                    return "recover-display"
            if win32event.WaitForSingleObject(ready_event, 0) != 0:
                raise PreviewStartupError("The projector stopped before all monitors supplied a frame.")
            if not verify and exit_code in (-1, 0xffffffff, 0x887A0005, 0x887A0007, 0x887A0026):
                return "recover-display"
            raise RuntimeError(f"Desktop preview stopped unexpectedly (projector exit {exit_code}).")
    finally:
        with ExitStack() as cleanup:
            if results:
                cleanup.callback(results.close)
            if render_log:
                cleanup.callback(render_log.close)
            if verification is not None:
                cleanup.callback(_stop_verifier, verification)
            if pose:
                cleanup.callback(_stop_tracker, pose)
            if child:
                cleanup.callback(_stop_projector, child, close)
            if window_workspace:
                cleanup.callback(window_workspace.detach)
            if verification is not None:
                # Only a verifier already finished when teardown starts can certify this session.
                verification_code = verification.poll()
    if qualification:
        if verification_code is None:
            raise RuntimeError(f"Qualification was interrupted. Results: {results.name}")
        if verification_code:
            raise subprocess.CalledProcessError(verification_code, str(script))
        return None
    return requested


def virtual_groups(devices=None):
    groups = {}
    for device in sorted(adapters() if devices is None else devices, key=lambda item: item.DeviceKey):
        if device.DeviceString == "Virtual Display Driver":
            key = device.DeviceKey.rsplit(chr(92), 1)[0]
            groups.setdefault(key, []).append(device.DeviceName)
    return groups


PERSISTENT_SIDE_SLOTS = ("0000", "0001", "0003", "0004", "0005")
PERSISTENT_CENTER_SLOT = "0002"
ROLE_SLOTS = dict(zip(ms.ALL_ROLES, (2, 0, 1, 3, 4, 5, 6, 7, 8)))
ALL_SIDE_SLOTS = tuple(f"{slot:04d}" for slot in ROLE_SLOTS.values() if slot != 2)


class ChangeAdapterLayout(Exception):
    def __init__(self, settings, reopen):
        self.settings = settings
        self.reopen = reopen


def persistent_groups(groups, slots=PERSISTENT_SIDE_SLOTS):
    """Match VRM-owned PnP instances to their current GDI outputs in slot order."""
    keys = []
    for slot in slots:
        path = rf"SYSTEM\CurrentControlSet\Enum\ROOT\VRMWORKSPACE\{slot}\Device Parameters"
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
                video_id = winreg.QueryValueEx(key, "VideoID")[0]
        except FileNotFoundError:
            continue
        match = next((k for k in groups if k.rsplit(chr(92),1)[-1].lower() == video_id.lower()), None)
        if match is not None:
            keys.append(match)
    return keys


def open_adapter_service(handles, legacy):
    from win32com.shell import shell, shellcon

    manager = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
    handles.callback(win32service.CloseServiceHandle, manager)
    access = win32service.SERVICE_START | win32service.SERVICE_QUERY_STATUS
    try:
        service = win32service.OpenService(manager, "VrmDisplayAdapters", access)
    except pywintypes.error as error:
        if error.winerror != 1060:  # ERROR_SERVICE_DOES_NOT_EXIST
            raise
        helper = HERE.parents[1] / "bin/VrmPersistentAdapters.exe"
        try:
            setup = shell.ShellExecuteEx(fMask=shellcon.SEE_MASK_NOCLOSEPROCESS, lpVerb="runas",
                lpFile=str(helper), lpParameters="install-service" if legacy else "install-service-owned",
                nShow=0)["hProcess"]
        except pywintypes.error as canceled:
            if canceled.winerror == 1223:
                raise RuntimeError("Approve the one-time installation of the VRM display service.") from None
            raise
        try:
            win32event.WaitForSingleObject(setup, win32event.INFINITE)
            code = win32process.GetExitCodeProcess(setup)
            if code:
                raise RuntimeError(f"VRM display service installation failed (Windows code {code}).")
        finally:
            setup.Close()
        service = win32service.OpenService(manager, "VrmDisplayAdapters", access)
    handles.callback(win32service.CloseServiceHandle, service)
    return service


def wait_adapter_service(service, ready=None):
    deadline = time.monotonic() + (90 if ready is not None else 30)
    while time.monotonic() < deadline:
        if ready is not None and win32event.WaitForSingleObject(ready, 100) == win32event.WAIT_OBJECT_0:
            return
        _, state, _, code, specific, _, _ = win32service.QueryServiceStatus(service)
        if state == win32service.SERVICE_STOPPED:
            code = specific if code == 1066 else code
            if code == 3010:
                raise RuntimeError("Windows requires a restart before VRM can connect its virtual monitors.")
            if code or ready is not None:
                raise RuntimeError(f"VRM display service stopped (Windows code {code}).")
            return
        if ready is None:
            time.sleep(.1)
    raise RuntimeError("Timed out waiting for the VRM display service.")


@contextmanager
def connected_adapters(legacy, roles):
    """Keep VRM's virtual monitor targets connected for the monitor workspace."""

    groups = virtual_groups()
    output = physical_output(displays(), groups, allow_active_virtual=True)
    mask = sum(1 << ROLE_SLOTS[role] for role in roles)
    token = uuid.uuid4().hex
    name = f"Global\\VRMAdapterSession-{os.getpid()}-{token}"
    with ExitStack() as handles:
        ready = win32event.CreateEvent(None, True, False, name + "-ready")
        handles.callback(ready.Close)
        stop = win32event.CreateEvent(None, True, False, name + "-stop")
        handles.callback(stop.Close)
        service = open_adapter_service(handles, legacy)
        config = ExitStack()
        started = False
        original_mode = api.EnumDisplaySettings(output, -1)
        pointer = recovery.desktop_cursor()
        original_groups = set(groups)
        recovery.write(output, groups, original_mode, pointer)
        try:
            config.enter_context(recovery.single_head_driver())
            win32service.StartService(service, [str(os.getpid()), token, "legacy" if legacy else "owned", str(mask)])
            started = True
            wait_adapter_service(service, ready)
            deadline = time.monotonic() + 45
            previous, stable_since = None, None
            while time.monotonic() < deadline:
                groups = virtual_groups()
                sides = set(persistent_groups(groups, ALL_SIDE_SLOTS))
                centers = set(groups) - sides if legacy else set(persistent_groups(groups, (PERSISTENT_CENTER_SLOT,)))
                if (len(sides) == len(roles) - 1 and len(centers) == 1 and
                        all(len(groups[key]) == 1 for key in centers | sides)):
                    observed = (groups, displays())
                    if observed != previous:
                        previous, stable_since = observed, time.monotonic()
                    elif time.monotonic() - stable_since >= 2:
                        break
                else:
                    previous, stable_since = None, None
                time.sleep(.25)
            else:
                raise RuntimeError("Windows did not enumerate the VRM monitor outputs.")
            config.close()
            # The legacy center may only become visible after the service starts.
            # Record its group, retaining the mode from before the hotplug.
            if groups.keys() - original_groups:
                recovery.write(output, original_groups.union(groups), original_mode, pointer)
            yield
        finally:
            try:
                try:
                    config.close()
                finally:
                    if started:
                        win32event.SetEvent(stop)
                        wait_adapter_service(service)
            finally:
                # Removing the adapters can make Windows reload a different TV
                # mode, even after the workspace restored the physical primary.
                recovery.restore(sys.modules[__name__])


@contextmanager
def isolated_sources(original_key):
    import win32event
    from win32com.shell import shell, shellcon
    helper = HERE.parents[1] / "bin/VrmTemporaryAdapters.exe"
    if not helper.is_file():
        raise RuntimeError("Build the temporary adapter helper with Start-VrmWebcam.ps1 -IsolatedAdapters.")
    stop = win32event.CreateEvent(None, True, False, f"Local\\VRMAdaptersStop-{os.getpid()}")
    process = None
    try:
        process = shell.ShellExecuteEx(fMask=shellcon.SEE_MASK_NOCLOSEPROCESS, lpVerb="runas",
            lpFile=str(helper), lpParameters=str(os.getpid()), nShow=0)["hProcess"]
        deadline = time.monotonic() + 90
        previous, stable_since = None, 0
        while time.monotonic() < deadline:
            code = win32process.GetExitCodeProcess(process)
            if code != 259:
                raise RuntimeError(f"Temporary adapter creation failed ({code & 0xffffffff:#010x})")
            groups = virtual_groups()
            if groups != previous:
                previous, stable_since = groups, time.monotonic()
            elif len(groups) == 3 and original_key in groups and time.monotonic() - stable_since > 6:
                left, right = sorted(set(groups) - {original_key})
                names = [groups[original_key][0], groups[left][0], groups[right][0]]
                print("Independent adapter outputs (center, left, right):", names, flush=True)
                yield names
                return
            time.sleep(.25)
        raise RuntimeError("Windows did not enumerate two stable temporary adapters.")
    finally:
        win32event.SetEvent(stop)
        if process:
            win32event.WaitForSingleObject(process, 10000)
            process.Close()
        stop.Close()


def detach(name):
    mode = api.EnumDisplaySettings(name, -1)
    mode.PelsWidth = mode.PelsHeight = mode.Position_x = mode.Position_y = 0
    mode.Fields = con.DM_POSITION | con.DM_PELSWIDTH | con.DM_PELSHEIGHT
    stage(name, mode)


def restart_host(mode, args, transition):
    entry = Path(sys.argv[0]).resolve()
    if entry.name == "workspace.py":
        command = [sys.executable, "-E", "-s", "-B", str(entry)]
    else:
        command = [sys.executable, "-Bu", str(entry), *args]
    state = {"mode": mode}
    if transition:
        state.update(home=transition.home, returning=transition.workspace.returning)
    print(f"Restarting VRM host in {mode} mode.", flush=True)
    subprocess.Popen(command, env={**os.environ, "VRM_RESTART_STATE": json.dumps(state)},
                     stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr,
                     creationflags=subprocess.CREATE_NO_WINDOW)


def launch(first_run=None, *, adapter_session=None):
    global shutdown_event
    USER.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    cover = None
    fullscreen = []

    @contextmanager
    def startup():
        nonlocal cover
        from startup_screen import StartupScreen
        current = displays()
        preferred = ms.load_preference(ms.PATH.with_name("physical-output.json"), None)
        output = next((name for name, info in current.items() if info["Flags"] & 1), None)
        for name in current:
            try:
                if preferred and recovery.monitor_id(name) == preferred:
                    output = name
                    break
            except pywintypes.error:
                continue
        for hwnd, pid, _ in snapshot_windows():
            try:
                info = api.GetMonitorInfo(api.MonitorFromWindow(hwnd, con.MONITOR_DEFAULTTONEAREST))
                if (not gui.IsIconic(hwnd) and not gui.GetWindowLong(hwnd, con.GWL_STYLE) &
                        (con.WS_CAPTION | con.WS_MAXIMIZE | con.WS_CHILD) and
                        gui.GetWindowRect(hwnd) == info["Monitor"]):
                    fullscreen.append((hwnd, pid, recovery.monitor_id(info["Device"]), info["Device"]))
            except pywintypes.error:
                continue
        cover = StartupScreen(output)
        cover.start()
        try:
            yield
        finally:
            cover.close()
            restore_fullscreen_windows(fullscreen)

    def ready(mode, center_device=None):
        if mode == "monitor":
            restore_fullscreen_windows(fullscreen, virtual_workspace=True, center_device=center_device)
        if cover:
            cover.close()
        ms.save(mode, destination=mode_path)

    restart_state = os.environ.pop("VRM_RESTART_STATE", None)
    interactive = "--verify-refresh" not in sys.argv
    with recovery.session_guard(sys.modules[__name__], sys.argv[1:], startup if interactive else None) as stop_event, ExitStack() as adapters_scope:
        if stop_event is None:
            return
        if interactive:
            import windows_startup
            try:
                windows_startup.migrate_legacy()
            except (OSError, pywintypes.error, pywintypes.com_error) as error:
                print(f"Could not migrate VRM sign-in shortcut: {error}", file=sys.stderr)
        shutdown_event = stop_event
        try:
            args = sys.argv[1:]
            mode_path = ms.PATH.with_name("workspace-mode.json")
            mode = ms.load_preference(mode_path, "monitor")
            if "--window-mode" in args:
                mode = "window"
            if "--hybrid-mode" in args:
                mode = "hybrid"
            if any(flag in args for flag in ("--monitor-mode", "--verify-refresh", "--center-only", "--isolated-adapters")):
                mode = "monitor"
            args = [arg for arg in args if arg not in ("--window-mode", "--monitor-mode", "--hybrid-mode", "--sign-in")]
            from window_zones import WindowModeChange, WindowWorkspace

            width = float(args[args.index("--screen-width")+1]) if "--screen-width" in args else .70
            transition = None
            if restart_state:
                state = json.loads(restart_state)
                mode = state["mode"]
                if mode in ("window", "hybrid"):
                    workspace = WindowWorkspace(width)
                    workspace.returning = {int(hwnd): tuple(entry) for hwnd, entry in state["returning"].items()}
                    transition = WindowModeChange(mode, workspace, state["home"])
            from_window = False
            notice = ""
            next_mode = None
            display_restarts = []
            rebuild_failures = 0
            connected_roles = None
            pending_layout = None
            layout_error = None
            while True:
                sys.argv[1:] = args
                if not rebuild_failures and next_mode != "resume-workspace" and (script := os.environ.get("VRM_PREPARE_MONITOR")):
                    subprocess.run(["powershell.exe", "-NoProfile", "-File", script, "-PrepareMonitor"],
                                   creationflags=subprocess.CREATE_NO_WINDOW, check=True)
                if mode == "window":
                    if connected_roles is not None:
                        adapters_scope.close()
                        connected_roles = None
                    from window_zones import run
                    sys.argv[1:] = [a for a in args if a != "--persistent-adapters"]
                    resume = {"workspace": transition.workspace} if transition else {}
                    result = run(shutdown_event, width, lambda: ready("window"), notice, **resume)
                    from_window = True
                    notice = ""
                else:
                    try:
                        roles = None
                        if rebuild_failures:
                            recovery.restore(sys.modules[__name__], retain_record=True)
                        if adapter_session is not None:
                            if mode == "hybrid" or "--center-only" in args:
                                roles = ("Center",)
                            else:
                                try:
                                    profile = pending_layout.settings if pending_layout else ms.load()
                                except (ValueError, TypeError, OSError, KeyError):
                                    profile = ms.defaults()
                                roles = tuple(active_roles(profile, len(ms.ALL_ROLES)))
                            if roles != connected_roles:
                                adapters_scope.close()
                                connected_roles = None
                                adapters_scope.enter_context(adapter_session(roles))
                                connected_roles = roles
                        if first_run and next_mode not in ("recover-display", "resume-workspace"):
                            first_run()
                        if mode == "hybrid":
                            result = session(lambda: ready("hybrid"), hybrid=True, roles=roles,
                                             workspace=transition.workspace if transition else None,
                                             home=transition.home if transition else None)
                        else:
                            if roles:
                                def monitor_ready(center_device=None):
                                    nonlocal pending_layout, layout_error
                                    if pending_layout:
                                        ms.save(pending_layout.settings)
                                    pending_layout = layout_error = None
                                    ready("monitor", center_device)
                                result = session(monitor_ready, roles=roles, pending=pending_layout, notice=layout_error)
                            else:
                                result = session(lambda center=None: ready("monitor", center))
                    except ChangeAdapterLayout as change:
                        pending_layout = change
                        continue
                    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError, pywintypes.error) as error:
                        if pending_layout:
                            layout_error = f"The previous monitor layout was restored. {error}"
                            pending_layout = None
                            continue
                        if (isinstance(error, recovery.DisplayTransitionError) and connected_roles is not None
                                and next_mode in ('recover-display', 'resume-workspace') and rebuild_failures < 4):
                            rebuild_failures += 1
                            print(f'Display still changing; retrying workspace rebuild ({rebuild_failures}/4): {error}', flush=True)
                            if win32event.WaitForSingleObject(shutdown_event, 1000 << rebuild_failures) == 0:
                                break
                            continue
                        if not from_window or recovery.PATH.exists():
                            raise
                        notice = f"{'Hybrid' if mode == 'hybrid' else 'Monitor'} mode could not start. {error}"
                        print(notice, file=sys.stderr, flush=True)
                        mode = "window"
                        continue
                    from_window = False
                rebuild_failures = 0
                transition = result if isinstance(result, WindowModeChange) else None
                next_mode = transition.mode if transition else result
                if next_mode in ("restart", "recover-display", "resume-workspace"):
                    if win32event.WaitForSingleObject(shutdown_event, 0) == 0:
                        return
                    if next_mode == "restart":
                        break
                    if next_mode == "recover-display":
                        now = time.monotonic()
                        display_restarts = [stamp for stamp in display_restarts if now - stamp < WORKSPACE_RESTART_INTERVAL]
                        if len(display_restarts) >= 3:
                            delay = max(0, WORKSPACE_RESTART_INTERVAL - (now - display_restarts[0]))
                            print("Waiting for the display configuration to settle before rebuilding.", flush=True)
                        else:
                            delay = len(display_restarts)
                        if delay and win32event.WaitForSingleObject(shutdown_event, max(1, round(1000 * delay))) == 0:
                            break
                        display_restarts.append(time.monotonic())
                        print("Rebuilding the VRM workspace after a display change.", flush=True)
                    elif next_mode == "resume-workspace":
                        adapters_scope.close()
                        connected_roles = None
                        display_restarts.clear()
                        print("Rebuilding the VRM workspace after Windows resumed.", flush=True)
                    continue
                mode = next_mode
                if mode not in ("window", "monitor", "hybrid"):
                    break
        finally:
            shutdown_event = None
    if next_mode == "restart":
        restart_host(mode, args, transition)


def restore_fullscreen_windows(windows, *, virtual_workspace=False, center_device=None):
    if not windows:
        return
    current = displays()
    monitors = {}
    if virtual_workspace:
        virtual = {name for names in virtual_groups().values() for name in names}
        center = next((info["Monitor"] for name, info in current.items() if name in virtual and
                       (name == center_device if center_device else info["Flags"] & 1)), None)
    else:
        for name, info in current.items():
            try:
                monitors[recovery.monitor_id(name)] = info["Monitor"]
            except pywintypes.error:
                continue
    for hwnd, pid, identity, name in windows:
        try:
            if (not gui.IsWindow(hwnd) or win32process.GetWindowThreadProcessId(hwnd)[1] != pid or
                    gui.IsIconic(hwnd) or gui.GetWindowLong(hwnd, con.GWL_STYLE) & con.WS_CAPTION):
                continue
            if virtual_workspace:
                info = api.GetMonitorInfo(api.MonitorFromWindow(hwnd, con.MONITOR_DEFAULTTONEAREST))
                rect = info["Monitor"] if info["Device"] in virtual else center
            else:
                rect = monitors.get(identity) if identity else current.get(name, {}).get("Monitor")
            if rect and gui.GetWindowRect(hwnd) != rect:
                x, y, right, bottom = rect
                gui.SetWindowPos(hwnd, 0, x, y, right-x, bottom-y,
                                 con.SWP_NOACTIVATE | con.SWP_NOZORDER | con.SWP_ASYNCWINDOWPOS)
        except pywintypes.error as error:
            print(f"Could not restore fullscreen window {hwnd}: {error}", file=sys.stderr, flush=True)


def session(on_ready=None, *, hybrid=False, workspace=None, home=None, roles=None, pending=None, notice=None):
    USER.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    current = displays()
    groups = virtual_groups()
    permanent = persistent_groups(groups, ALL_SIDE_SLOTS)
    base = set(groups) - set(permanent)
    if "--persistent-adapters" in sys.argv:
        base = (base & set(persistent_groups(groups, (PERSISTENT_CENTER_SLOT,)))) or base
    if len(base) != 1:
        raise RuntimeError("Expected one center virtual adapter alongside any configured VRM side adapters.")
    key = base.pop()
    original_heads = groups[key]
    uses_persistent = (roles is not None or "--persistent-adapters" in sys.argv or
                       len(permanent) >= 2 and "--isolated-adapters" in sys.argv)
    output = physical_output(current, groups, allow_active_virtual=uses_persistent,
                             allow_virtual_primary=uses_persistent)
    if len(original_heads) < (1 if hybrid else 3) and not uses_persistent:
        raise RuntimeError("Three installed virtual outputs and one active physical output are required.")
    isolated = "--isolated-adapters" in sys.argv
    require_permanent = "--persistent-adapters" in sys.argv
    if require_permanent:
        sys.argv.remove("--persistent-adapters")
        if roles is None and len(permanent) < 2 and not hybrid:
            raise RuntimeError("Run Setup-VrmPersistentAdapters.ps1 once before launching persistent fast mode.")
    if isolated:
        sys.argv.remove("--isolated-adapters")
    verify = "--verify-refresh" in sys.argv
    if verify:
        sys.argv.remove("--verify-refresh")
    center_only = "--center-only" in sys.argv
    if center_only:
        sys.argv.remove("--center-only")
        if isolated or (require_permanent and roles is None):
            raise RuntimeError("A center-only test uses the installed adapter directly.")
    windows = snapshot_windows()
    if roles is None:
        physical = api.EnumDisplaySettings(output, -1)
        if recovery.physical_path().exists() or not current[output]["Flags"] & 1:
            physical.Position_x = physical.Position_y = 0
        recovery.write(output, groups, physical, recovery.desktop_cursor())
    try:
        if len(current) > 1:
            print("Reconfiguring active VRM virtual displays.", flush=True)
        if uses_persistent:
            sources = nullcontext([original_heads[0], *(groups[k][0] for k in permanent)])
            print(f"Using {1 + len(permanent)} independent virtual adapters without elevation.", flush=True)
        else:
            sources = isolated_sources(key) if isolated else nullcontext(original_heads)
        with sources as heads:
            if hybrid:
                from window_zones import run
                width = float(sys.argv[sys.argv.index("--screen-width")+1]) if "--screen-width" in sys.argv else .70
                slot = key, original_heads.index(heads[0])
                return run(shutdown_event, width, on_ready, workspace=workspace,
                           output=output, home_slot=slot, home=home)
            layout_heads = heads if uses_persistent else heads[:1 if center_only else 3]
            return run_layout(output, layout_heads, verify, on_ready, roles=roles, pending=pending, notice=notice)
    finally:
        recovery.restore(sys.modules[__name__], windows, retain_record=roles is not None)


def restore_session(output, physical, original, windows, pointer):
    errors = []
    def attempt(label, fn, *args):
        try:
            fn(*args)
            return True
        except Exception as exc:
            errors.append(f"{label}: {exc}")
            return False

    def release_cursor():
        if not USER.ClipCursor(None):
            raise ctypes.WinError()
    attempt("release cursor", release_cursor)
    prior_errors = len(errors)
    # Only detach sources once Windows accepts the physical primary mode.
    if attempt(output, stage, output, physical, True):
        for name, mode in original.items():
            mode.Fields = con.DM_POSITION | con.DM_PELSWIDTH | con.DM_PELSHEIGHT
            mode.Position_x = mode.Position_y = mode.PelsWidth = mode.PelsHeight = 0
            attempt(name, stage, name, mode)
        attempt("commit display modes", commit)

    display_errors = len(errors) > prior_errors

    def restore_window(hwnd, pid, placement):
        if gui.IsWindow(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == pid:
            try:
                gui.SetWindowPlacement(hwnd, placement)
            except pywintypes.error as error:
                if error.winerror != 5:
                    raise
                print(f"Windows declined placement of protected window {hwnd}.", file=sys.stderr, flush=True)

    for hwnd, pid, placement in windows:
        attempt(f"window {hwnd}", restore_window, hwnd, pid, placement)
    try:
        api.SetCursorPos(pointer)
    except pywintypes.error as error:
        # A desktop can reject cursor input while still accepting display modes.
        # Replaying the entire topology on every launch cannot restore that input.
        print(f"Windows declined cursor restoration: {error}", file=sys.stderr, flush=True)
    if errors:
        error_type = recovery.DisplayTransitionError if display_errors else RuntimeError
        raise error_type("Incomplete workspace restoration: " + "; ".join(errors))
    print("Restored display topology and starting window placements.", flush=True)


def available_modes(name):
    modes = {}
    index = 0
    while True:
        try:
            mode = api.EnumDisplaySettings(name, index)
        except pywintypes.error:
            break
        index += 1
        w,h = mode.PelsWidth, mode.PelsHeight
        if mode.DisplayOrientation % 2:
            w,h = h,w
        if mode.BitsPerPel == 32:
            modes.setdefault((w,h), set()).add(mode.DisplayFrequency)
    return modes


def higher_physical_refresh(output, physical, center, pane):
    target = min(165, pane.get("refresh_hz") or 165)
    if physical.DisplayFrequency >= target:
        return None
    size = physical.PelsWidth, physical.PelsHeight
    if physical.DisplayOrientation % 2:
        size = size[::-1]
    physical_rates = available_modes(output).get(size, set())
    center_rates = available_modes(center).get((pane["width"], pane["height"]), set())
    return max((hz for hz in physical_rates & center_rates if physical.DisplayFrequency < hz <= target),
               default=None)


def offer_high_refresh(physical, hz):
    from glass_panel import show_prompt

    root = tk.Tk()
    root.withdraw()
    stop_check = None
    try:
        root.iconbitmap(default=str(WORKSPACE_ICON))
        ms.theme(root)
        use_high_refresh = tk.BooleanVar(root, True)
        monitor = api.MonitorFromPoint((physical.Position_x, physical.Position_y), con.MONITOR_DEFAULTTONEAREST)
        area = api.GetMonitorInfo(monitor)["Work"]

        def add_switch(dialog):
            nonlocal stop_check
            SettingsWidgets(dialog, lambda action: action()).switch(dialog.body, HIGH_REFRESH_LABEL, use_high_refresh)

            def check_stop():
                nonlocal stop_check
                stop_check = None
                if win32event.WaitForSingleObject(shutdown_event, 0) == 0:
                    dialog.window.destroy()
                else:
                    stop_check = root.after(100, check_stop)

            if shutdown_event is not None:
                stop_check = root.after(100, check_stop)

        accepted = show_prompt(root, "Recommended settings",
                               f"Your display and Center can run at {hz} Hz. VRM can raise your display "
                               f"from {physical.DisplayFrequency} Hz for smoother motion while Monitor mode is open. "
                               "Windows may briefly blank the display. VRM restores the previous rate when you leave.",
                               area, confirm="Apply choices", cancel="Keep current settings", content=add_switch)
        return accepted and use_high_refresh.get()
    finally:
        if stop_check is not None:
            root.after_cancel(stop_check)
        root.destroy()


def configure_physical_refresh(output, center, pane):
    path = ms.PATH.with_name("high-refresh.json")
    enabled = ms.load_preference(path, {}).get("enabled")
    if enabled is False:
        return
    try:
        physical = api.EnumDisplaySettings(output, -1)
        hz = higher_physical_refresh(output, physical, center, pane)
        if hz is None:
            return
        mode = api.EnumDisplaySettings(output, -1)
        mode.DisplayFrequency = hz
        mode.Fields = con.DM_DISPLAYFREQUENCY | con.DM_PELSWIDTH | con.DM_PELSHEIGHT | con.DM_BITSPERPEL
        if api.ChangeDisplaySettingsEx(output, mode, con.CDS_TEST):
            return
        if enabled is not True:
            enabled = offer_high_refresh(physical, hz)
            if shutdown_event is not None and win32event.WaitForSingleObject(shutdown_event, 0) == 0:
                return
            ms.save({"enabled": enabled}, destination=path)
    except (OSError, pywintypes.error, tk.TclError) as error:
        return f"Could not use a higher physical refresh rate. {error}"
    if not enabled:
        return

    try:
        # The subsequent topology commit stages positions against the registered display modes.
        # The recovery journal already holds the original physical mode.
        applied = api.ChangeDisplaySettingsEx(output, mode, con.CDS_UPDATEREGISTRY) == 0
    except pywintypes.error:
        applied = False
    actual = api.EnumDisplaySettings(output, -1).DisplayFrequency
    if applied and actual == hz:
        return
    if (api.ChangeDisplaySettingsEx(output, physical, con.CDS_UPDATEREGISTRY)
            or api.EnumDisplaySettings(output, -1).DisplayFrequency != physical.DisplayFrequency):
        raise RuntimeError("Windows could not restore the physical refresh rate.")
    return f"Windows declined the requested {hz} Hz physical refresh rate."


def native_rects(settings, roles):
    # Convert the visual seam midpoint into a shared Windows desktop coordinate.
    # Only layout commits change Windows topology; head motion never moves HWNDs.
    import preview
    import numpy as np
    width = float(sys.argv[sys.argv.index("--screen-width")+1]) if "--screen-width" in sys.argv else .70
    # Curvature is a rendering adjustment. Keep Windows seams based on the flat layout.
    world = preview.workspace_world({r: dict(settings[r], curvature=0) for r in roles},width,preview.NEUTRAL)
    quads = {r: preview.project(world[r],width) for r in roles}
    sizes = {r: ((p["height"],p["width"]) if p["orientation"]%2 else (p["width"],p["height"]))
             for r in roles for p in (settings[r],)}
    w,h = sizes["Center"]
    rects = {"Center": (0,0,w,h)}
    # Attach the nearest facing edge first, including stacked monitors or two on one side.
    edges = (((1,2),(0,3),0,1),((0,3),(1,2),0,-1),((3,2),(0,1),1,1),((0,1),(3,2),1,-1))
    while len(rects) < len(sizes):
        candidates = []
        remaining = sizes.keys() - rects.keys()
        primary_roles = remaining.intersection(ms.ROLES)
        place = primary_roles or (next(role for role in roles if role in remaining),)
        for parent in rects:
            for role in place:
                for ei,(a,b,axis,sign) in enumerate(edges):
                    delta = quads[role].mean(axis=0)-quads[parent].mean(axis=0)
                    if primary_roles and delta[axis]*sign < 0: continue
                    edge = quads[parent][list(a)]
                    target = quads[role][list(b)].mean(axis=0)
                    candidates.append((float(np.linalg.norm(target-edge.mean(axis=0))),role,parent,ei))
        for _,role,parent,ei in sorted(candidates):
            a,b,axis,sign = edges[ei]
            cross = 1-axis
            edge = quads[parent][list(a)]
            tangent = edge[1]-edge[0]
            target = quads[role][list(b)].mean(axis=0)
            fraction = float(np.dot(target-edge[0],tangent)/max(np.dot(tangent,tangent),1e-8))
            start = list(rects[parent][:2])
            start[axis] += sizes[parent][axis] if sign>0 else -sizes[role][axis]
            offset = round(sizes[parent][cross]*fraction-sizes[role][cross]/2)
            p = settings[role]
            automatic = p["desktop_x"] is None and p["desktop_y"] is None
            if automatic and sizes[parent][cross] == sizes[role][cross] and abs(offset) <= sizes[role][cross] * .005:
                # Keep nearly aligned, equal-sized automatic desktops on a common edge.
                offset = 0
            if automatic or not primary_roles:
                # Visual gaps and different pixel densities can put the projected seam off the desktop edge.
                overlap = min(64, sizes[role][cross], sizes[parent][cross])
                offset = max(overlap-sizes[role][cross], min(sizes[parent][cross]-overlap, offset))
            start[cross] += offset
            x,y = (start[i] if p[k] is None else p[k] for i,k in enumerate(("desktop_x","desktop_y")))
            w,h = sizes[role]
            if (automatic or not primary_roles) and any(
                    x < r and l < x+w and y < b and t < y+h for l,t,r,b in rects.values()):
                continue
            rects[role] = (x,y,x+w,y+h)
            break
        else:
            raise ValueError("Could not place a Windows desktop without overlap.")
    connected = {"Center"}
    for _ in roles:
        for role, (l,t,r,b) in rects.items():
            for other, (L,T,R,B) in rects.items():
                if role == other:
                    continue
                dx, dy = min(r,R)-max(l,L), min(b,B)-max(t,T)
                if dx > 0 and dy > 0:
                    raise ValueError("Windows desktop rectangles must not overlap.")
                if other in connected and ((dx == 0 and dy > 0) or (dy == 0 and dx > 0)):
                    connected.add(role)
    if len(connected) != len(rects):
        raise ValueError("Each Windows desktop must share an edge with another reachable monitor.")
    return rects


def apply_layout(output, devices, settings, *, physical_primary=False):
    rects = native_rects(settings, devices)
    physical = api.EnumDisplaySettings(output, -1)
    preference = ms.load_preference(recovery.PATH.with_name("physical-output-mode.json"), {})
    requested_physical = preference.get("monitor") and recovery.monitor_id(output) == preference["monitor"]
    if requested_physical:
        physical.PelsWidth = preference["width"]
        physical.PelsHeight = preference["height"]
        physical.DisplayFrequency = preference["refresh_hz"]
    rightmost = max(rects, key=lambda r: rects[r][2])
    positions = {output: (rects[rightmost][2], rects[rightmost][1])}
    if physical_primary:
        dx, dy = positions[output]
        rects = {role: (left-dx, top-dy, right-dx, bottom-dy)
                 for role, (left, top, right, bottom) in rects.items()}
        positions[output] = (0, 0)
    modes = {output: physical}
    for role,name in devices.items():
        p = settings[role]
        options = available_modes(name).get((p["width"], p["height"]), ())
        target = min(165, physical.DisplayFrequency) if role == "Center" else 60
        if not options:
            raise ValueError(f"{role} does not support the selected resolution.")
        mode = api.EnumDisplaySettings(name, 0)
        l,t,r,b = rects[role]
        if p.get("refresh_hz") is not None:
            if p["refresh_hz"] not in options:
                raise ValueError(f"{role} does not support {p['refresh_hz']} Hz at the selected resolution.")
            mode.DisplayFrequency = p["refresh_hz"]
        elif role == "Center":
            mode.DisplayFrequency = max((hz for hz in options if hz <= target), default=min(options))
        else:
            mode.DisplayFrequency = min((hz for hz in options if hz >= 60), default=max(options))
        mode.DisplayOrientation = ms.desktop_orientation(p)
        mode.PelsWidth, mode.PelsHeight = r-l,b-t
        modes[name], positions[name] = mode, (l,t)
    heads = list(devices.values())
    extra = set(displays()) - {output, *heads}
    if extra:
        virtual = {name for group in virtual_groups().values() for name in group}
        foreign = extra - virtual
        if foreign and recovery.physical_path().exists():
            snapshot = json.loads(recovery.physical_path().read_text(encoding="utf-8"))
            saved = {item["monitor"] for item in snapshot["displays"] if item["monitor"] != snapshot.get("output")}
            foreign = {name for name in foreign if recovery.monitor_id(name) not in saved}
        if foreign:
            raise RuntimeError(f"Unexpected physical output appeared: {sorted(foreign)[0]}")
    primary = output if physical_primary else devices["Center"]
    for name in sorted(positions, key=lambda name: name != primary):
        x,y = positions[name]
        mode = modes[name]
        mode.Position_x, mode.Position_y = x,y
        mode.Fields = con.DM_POSITION
        if name != output:
            mode.Fields |= con.DM_PELSWIDTH | con.DM_PELSHEIGHT | con.DM_DISPLAYORIENTATION | con.DM_DISPLAYFREQUENCY
        elif requested_physical:
            mode.Fields |= con.DM_PELSWIDTH | con.DM_PELSHEIGHT | con.DM_DISPLAYFREQUENCY
        stage(name, mode, name == primary)
        if name == primary:
            for spare in sorted(extra):
                detach(spare)
    commit()
    return {name: rects[role] for role, name in devices.items()}


def projector_path():
    installed = HERE.parents[1] / "bin/Vrm.exe"
    return installed if installed.exists() else HERE.parents[1] / "bin/Release/net10.0-windows10.0.26100.0/Vrm.exe"


def configure(output, selected_slots, settings, *, physical_primary=False):
    # PnP can renumber a new adapter's GDI outputs during the first mode change.
    # Resolve its registry slot again if the topology changes while settling.
    for attempt in range(4):
        groups = virtual_groups()
        try:
            devices = {role: groups[key][i] for role, (key, i) in selected_slots.items()}
        except (KeyError, IndexError):
            time.sleep(.5)
            continue
        primary = output if physical_primary else devices["Center"]
        try:
            expected = apply_layout(output, devices, settings, physical_primary=physical_primary)
        except (pywintypes.error, RuntimeError):
            if attempt == 3 or virtual_groups() == groups:
                raise
            continue
        for _ in range(8):
            time.sleep(.25)
            active = displays()
            if (set(active) != {*devices.values(), output} or not active[primary]["Flags"] & 1 or
                    any(active[name]["Monitor"] != rect for name, rect in expected.items())):
                break
        else:
            # HDR changes can reset the target mode. Resolve the slots, apply the
            # saved layout and verify SDR again before starting any captures.
            if output in devices.values():
                raise RuntimeError("The physical output was also selected as a virtual desktop.")
            color = subprocess.run([str(projector_path()), "--ensure-virtual-sdr", *devices.values()],
                                   creationflags=subprocess.CREATE_NO_WINDOW)
            if color.returncode == 0:
                break
            if attempt == 3:
                raise OSError("Windows did not retain SDR on all virtual desktops.")
    else:
        raise RuntimeError("Windows did not retain the requested monitor layout.")
    preference = ms.load_preference(recovery.PATH.with_name("physical-output-mode.json"), {})
    if preference.get("monitor") and recovery.monitor_id(output) == preference["monitor"]:
        actual = api.EnumDisplaySettings(output, -1)
        if (actual.PelsWidth, actual.PelsHeight, actual.DisplayFrequency) != (
                preference["width"], preference["height"], preference["refresh_hz"]):
            raise RuntimeError("Windows did not apply the requested physical output mode.")
    for role, name in devices.items():
        actual = api.EnumDisplaySettings(name, -1)
        requested_rate = settings[role].get("refresh_hz")
        if requested_rate is not None and actual.DisplayFrequency != requested_rate:
            raise RuntimeError(f"Windows applied {actual.DisplayFrequency} Hz to {role} instead of {requested_rate} Hz.")
        if actual.DisplayOrientation != ms.desktop_orientation(settings[role]):
            raise RuntimeError(f"Windows declined {role} orientation.")
    return devices, active


def active_roles(settings, capacity):
    return [role for role in ms.ALL_ROLES[:capacity]
            if role in settings and (role == "Center" or settings[role].get("enabled", True))]


def projection_signature(output, devices):
    try:
        modes = []
        for name in (output, *devices.values()):
            mode = api.EnumDisplaySettings(name, -1)
            modes.append((mode.PelsWidth, mode.PelsHeight, mode.DisplayFrequency, mode.DisplayOrientation))
        identity = recovery.monitor_id(output)
        return (identity, displays(), virtual_groups(), modes) if identity else None
    except pywintypes.error:
        return None


def run_layout(output, heads, verify=False, on_ready=None, *, roles=None, pending=None, notice=None):
    primary_path = ms.PATH.with_name("physical-primary.json")
    physical_primary = ms.load_preference(primary_path, not verify) is True
    previous_primary = None

    def configure_monitors(slots, profile):
        return configure(output, slots, profile, physical_primary=physical_primary)

    groups = virtual_groups()
    slots = {name: (key, i) for key, names in groups.items() for i, name in enumerate(names)}
    available = [slots[name] for name in heads]
    if len(heads) >= len(ms.ROLES):
        # Allocate one output per adapter first, then use spares on side adapters.
        keys = tuple(dict.fromkeys(key for key, _ in available[1:] + available[:1]))
        available.extend(slots[name] for key in keys for name in groups[key] if name not in heads)
    capacity = len(ms.ALL_ROLES) if roles else min(len(available), len(ms.ALL_ROLES))
    available = dict(zip(roles or ms.ALL_ROLES, available))
    base_slots = {role: available[role] for role in ms.ROLES if role in available}
    layout_notice = notice
    try:
        settings = pending.settings if pending else ms.load()
    except (ValueError, TypeError, KeyError, OSError):
        if verify:
            raise
        settings = ms.defaults()
        layout_notice = "Your saved layout could not be loaded. Apply a layout to replace it."
    selected_slots = {role: available[role] for role in (roles or active_roles(settings, capacity))}
    if verify and len(heads) > 1:
        missing = set(active_roles(settings, len(ms.ALL_ROLES))) - selected_slots.keys()
        if missing:
            raise RuntimeError("Cannot verify the saved layout. Unavailable monitors: " + ", ".join(sorted(missing)))
    if not verify:
        refresh_notice = configure_physical_refresh(output, heads[0], settings["Center"])
        if refresh_notice and not layout_notice:
            layout_notice = refresh_notice
        if shutdown_event is not None and win32event.WaitForSingleObject(shutdown_event, 0) == 0:
            return
    try:
        devices, active = configure_monitors(selected_slots, settings)
    except (ValueError, RuntimeError, pywintypes.error):
        if verify or roles or settings == ms.defaults():
            raise
        settings = ms.defaults()
        selected_slots = base_slots
        devices, active = configure_monitors(selected_slots, settings)
        layout_notice = "Using a temporary default layout. Your saved layout is preserved."
    rollback = None
    reopen = pending.reopen if pending else None
    reattaching = False
    while True:
        signature = projection_signature(output, devices) if roles and not verify and not reattaching else None
        try:
            def layout_ready():
                nonlocal previous_primary
                if previous_primary is not None:
                    previous_primary = None
                    ms.save(physical_primary, destination=primary_path)
                if rollback:
                    ms.save(settings)
                if on_ready:
                    on_ready(devices["Center"])
            request = run_preview(devices, output, verify, settings, layout_notice, capacity, reopen,
                                  layout_ready if not verify and (on_ready or rollback or previous_primary is not None) else None)
            if previous_primary is not None and request in ('recover-display', 'resume-workspace'):
                raise PreviewStartupError('Display changed before the new primary presented a frame.')
            if (request == 'recover-display' and signature is not None and not rollback and not pending
                    and signature == projection_signature(output, devices)):
                print('Display layout unchanged; reconnecting projection without detaching monitors.', flush=True)
                reattaching = True
                reopen = None
                continue
            on_ready = None
        except PreviewStartupError as error:
            if previous_primary is not None:
                physical_primary, previous_primary = previous_primary, None
                devices, _ = configure_monitors(selected_slots, settings)
                layout_notice = f"The previous primary display was restored. {error}"
                continue
            if reattaching:
                return 'recover-display'
            if physical_primary and not verify and not rollback and not pending:
                physical_primary = False
                devices, _ = configure_monitors(selected_slots, settings)
                layout_notice = f"Using Center as primary for this session. {error}"
                reopen = "settings"
                continue
            if verify or roles:
                raise
            if rollback is not None:
                selected_slots, settings = rollback
            elif selected_slots.keys() - base_slots.keys():
                selected_slots = {role: slot for role, slot in selected_slots.items() if role in base_slots}
            else:
                raise
            devices, _ = configure_monitors(selected_slots, settings)
            rollback = None
            reopen = None
            layout_notice = f"The previous monitor layout was restored. {error}"
            continue
        reattaching = False
        rollback = None
        layout_notice = None
        if request is None:
            break
        if request in ("window", "restart", "recover-display", "resume-workspace"):
            return request
        if request in ("physical-primary", "center-primary"):
            previous_primary = physical_primary
            physical_primary = request == "physical-primary"
            reopen = "settings"
            try:
                devices, _ = configure_monitors(selected_slots, settings)
            except (ValueError, RuntimeError, OSError, pywintypes.error) as error:
                physical_primary, previous_primary = previous_primary, None
                devices, _ = configure_monitors(selected_slots, settings)
                layout_notice = f"The previous primary display was restored. {error}"
            continue
        candidate, reopen = request
        if roles and tuple(active_roles(candidate, capacity)) != roles:
            raise ChangeAdapterLayout(candidate, reopen)
        next_slots = (selected_slots if verify and not reopen else
                      {role: available[role] for role in active_roles(candidate, capacity)})
        try:
            devices, _ = configure_monitors(next_slots, candidate)
            rollback = selected_slots, settings
            settings = candidate
            selected_slots = next_slots
        except (ValueError, RuntimeError, OSError, pywintypes.error) as error:
            devices, _ = configure_monitors(selected_slots, settings)
            reopen = None
            layout_notice = f"The previous layout was restored. {error}"
        verify = False


if __name__ == "__main__":
    sys.modules.setdefault("desktop_session", sys.modules[__name__])
    launch(adapter_session=(lambda roles: connected_adapters(legacy=True, roles=roles)) if os.environ.get("VRM_PREPARE_MONITOR") else None)
