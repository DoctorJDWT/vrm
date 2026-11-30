"""Host a tracked monitor workspace and restore the initial Windows layout on exit."""
import ctypes
from ctypes import wintypes
import json
import os
import re
import uuid
import winreg
from contextlib import contextmanager, nullcontext
from pathlib import Path
import subprocess
import sys
import tkinter as tk
from tkinter import filedialog
from tempfile import NamedTemporaryFile
import time

from camera_presence import AWAY, PRESENT, UNKNOWN
import monitor_settings as ms
import recovery
import pywintypes
import win32api as api
import win32con as con
import win32gui as gui
import win32process
import win32event

USER = ctypes.windll.user32
USER.GetPropW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
USER.GetPropW.restype = wintypes.HANDLE
HERE = Path(__file__).resolve().parent
shutdown_event = None
WORKSPACE_ICON = HERE.parents[1] / "assets" / "vrm-workspace.ico"


def set_startup_shortcut(path, enabled):
    if not enabled:
        path.unlink(missing_ok=True)
        return
    from win32com.client import Dispatch
    root = HERE.parents[1]
    launcher = root / "Open-Vrm.vbs"
    if not launcher.is_file() and not (root / "python/pythonw.exe").is_file():
        raise FileNotFoundError(launcher)
    shortcut = Dispatch("WScript.Shell").CreateShortcut(str(path))
    if (root / "python/pythonw.exe").is_file():
        shortcut.TargetPath = str(root / "python/pythonw.exe")
        shortcut.Arguments = f'-E -s -B "{HERE / "workspace.py"}"'
    else:
        shortcut.TargetPath = str(Path(os.environ["SystemRoot"]) / "System32" / "wscript.exe")
        shortcut.Arguments = f'"{launcher}"'
    shortcut.WorkingDirectory = str(root)
    shortcut.IconLocation = f"{WORKSPACE_ICON},0"
    shortcut.Description = "Open the head-tracked VRM workspace"
    shortcut.Save()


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


def physical_output(current, groups, allow_active_virtual=False):
    virtual = {name for names in groups.values() for name in names}
    physical = current.keys() - virtual
    if len(physical) == 1:
        output = next(iter(physical))
        if len(current) == 1 or (allow_active_virtual and current[output]["Flags"] & 1):
            return output
    raise RuntimeError("In Windows Display Settings, enable only the physical monitor, then start VRM again.")


def stage(name, mode, primary=False):
    flags = con.CDS_UPDATEREGISTRY | con.CDS_NORESET | (con.CDS_SET_PRIMARY if primary else 0)
    code = api.ChangeDisplaySettingsEx(name, mode, flags)
    if code:
        raise RuntimeError(f"Windows declined display mode for {name} ({code})")


def commit():
    code = api.ChangeDisplaySettingsEx()
    if code:
        raise RuntimeError(f"Windows declined desktop layout ({code})")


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


class PreviewStartupError(RuntimeError):
    pass


def run_preview(devices, output, verify=False, settings=None, layout_notice=None, capacity=None,
                reopen=None, on_ready=None, window_workspace=None, stop_event=None, *, projector_exe=None):
    settings = settings or ms.load()
    profile = window_workspace.profile if window_workspace else ms.PATH
    hybrid_home = window_workspace.home if window_workspace else None
    stop_event = stop_event or shutdown_event
    capacity = len(devices) if capacity is None else capacity
    requested = None
    controls = tk.Tk()
    controls.withdraw()
    controls.iconbitmap(default=str(WORKSPACE_ICON))
    controls.title("VRM workspace controls")
    controls.geometry("420x275+780+420")
    wallpaper_title = "VRM Wallpaper " + uuid.uuid4().hex
    from layout_preview import LayoutPreview
    channel = "Local\\VRMLayout-" + uuid.uuid4().hex
    settings_event = win32event.CreateEvent(None, False, False, channel + "-settings")
    restart_event = win32event.CreateEvent(None, False, False, channel + "-restart")
    ready_event = win32event.CreateEvent(None, True, False, channel + "-ready")
    bridge = LayoutPreview(channel)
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

    def save_wallpaper(candidate):
        nonlocal saved_wallpaper
        try:
            ms.save(candidate, destination=wallpaper_path)
        except OSError as error:
            panel.prompt("Wallpaper Engine", str(error))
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
        elif win32event.WaitForSingleObject(restart_event, 0) == 0 and requested is None:
            requested = "restart"
            close()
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
        if controls.winfo_viewable() and current_section.get() == "Displays & performance":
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
        PRESENT: "Face detected. Hides after 3 seconds out of view.",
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
        camera_enabled.set(auto_hide)
        reveal_choice.set(reveal_options[int(manual_reveal)])
        reveal_selector.configure(state="readonly" if auto_hide else "disabled")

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
            UNAVAILABLE: "Hand tracking could not start. Turn it off and on to retry.",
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
                        draw("Hand tracking could not start. Press Esc and toggle Hand gestures off and on.")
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
            try:
                ms.save(candidate, destination=profile)
            except OSError as error:
                hinged.set(settings["Center"].get("hinged_sides", False))
                panel.prompt("Hinged sides", str(error))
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
        if has_hinged_sides:
            hinged.set(settings["Center"].get("hinged_sides", False))
        if not verify:
            highlight_layout()

    def adjust(role="Center", tab=None):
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
                    remove_monitor=None if verify else remove_monitor, window_zones=bool(window_workspace),
                    initial_role=role, initial_tab=tab, source_actions=source_actions,
                    source_status=main_status if window_workspace else None, virtual_home=hybrid_home)
        finally:
            editing_layout = False
            if child.poll() is None and gui.IsWindow(hwnd) and requested is None:
                refresh_layout_controls()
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

    def change_monitors(editor_panel, title, role, *, enable):
        if requested is not None or child.poll() is not None:
            return
        active = set(devices)
        if enable:
            active.add(role)
        else:
            active.remove(role)
        candidate = {**ms.defaults((role,)), **settings}
        for name in ms.ALL_ROLES[:capacity]:
            if name in candidate and (name in active) != candidate[name].get("enabled", True):
                candidate[name] = {**candidate[name], "enabled": name in active}
        try:
            apply(candidate, active_roles(candidate, capacity), reopen="editor")
        except ValueError as error:
            editor_panel.prompt(title, str(error))

    gap = panel.px(6)
    tutorial = "Quick tutorial"
    tutorial_path = ms.PATH.with_name("quick-tutorial-shown.json")
    tutorial_pending = not verify and not ms.load_preference(tutorial_path, False)
    destinations = ("Workspace", "Displays & performance", "Tracking & input", "Appearance", "General", tutorial)
    section_path = ms.PATH.with_name("settings-section.json")
    remembered_section = ms.load_preference(section_path, destinations[0])
    active_page = remembered_section if remembered_section in destinations else destinations[0]
    current_section = tk.StringVar(controls, active_page)
    workspace_mode = "Hybrid" if hybrid_home else "Window" if window_workspace else "Monitor"
    panel.itemconfigure(panel.title, text=f"Settings   ·   {workspace_mode} mode")
    controls.title(f"VRM Settings — {workspace_mode} mode")
    pages = {name: ttk.Frame(panel.body) for name in destinations}
    for page in pages.values():
        page.columnconfigure(0, weight=1)
    rail = ttk.Frame(panel.scroll_area, padding=(gap, gap))
    compact_nav = ttk.Frame(panel.scroll_area, padding=(gap, gap))
    ttk.Label(compact_nav, text="Section").pack(side="left", padx=(0, gap))
    section_selector = ttk.Combobox(compact_nav, values=destinations, state="readonly", textvariable=current_section)
    section_selector.pack(side="left", expand=True, fill="x")
    rail_buttons = {}

    def select_section(name):
        nonlocal active_page
        if name != active_page:
            pages[active_page].grid_remove()
            active_page = name
            current_section.set(name)
            pages[name].grid(row=0, column=0, sticky="ew")
            try:
                ms.save(name, destination=section_path)
            except OSError as error:
                print(f"Could not remember settings section: {error}", file=sys.stderr)
        for destination, button in rail_buttons.items():
            button.configure(style="Selected.Nav.TButton" if destination == name else "Nav.TButton")
        if performance_apply is not None:
            if name == "Displays & performance":
                performance_apply.grid()
                refresh_performance()
            else:
                performance_apply.grid_remove()
        panel.resize_to_content()
        panel.viewport.yview_moveto(0)

    for index, name in enumerate(destinations):
        button = ttk.Button(rail, text=name, style="Nav.TButton", command=lambda name=name: select_section(name))
        button.grid(row=index, column=0, sticky="ew", pady=(0, gap))
        rail_buttons[name] = button
    section_selector.bind("<<ComboboxSelected>>", lambda _: select_section(current_section.get()))

    def configure_navigation(area):
        left, top, right, bottom = area
        wide = right - left >= panel.px(720) and bottom - top >= panel.px(500)
        tight = right - left < panel.px(390)
        panel.itemconfigure(panel.title, text=f"Settings · {workspace_mode}" if tight else
                            f"Settings   ·   {workspace_mode} mode",
                            font=("Segoe UI", 13 if tight else 15, "bold"))
        close_settings.configure(text="Close" if tight else "Close settings")
        if performance_apply is not None:
            performance_apply.configure(text="Apply FPS settings" if tight else "Apply performance settings")
        if wide:
            compact_nav.grid_remove()
            rail.grid(row=1, column=0, sticky="ns")
            controls.update_idletasks()
            panel.rail_width = rail.winfo_reqwidth()
            panel.minimum_height = rail.winfo_reqheight()
        else:
            rail.grid_remove()
            compact_nav.grid(row=0, column=0, columnspan=3, sticky="ew")
            panel.rail_width = 0
            panel.minimum_height = 0
        panel.width = panel.px(670 if wide else 430)

    def focus_section():
        if controls.winfo_viewable():
            (rail_buttons[active_page] if panel.rail_width else section_selector).focus_set()

    def section(destination, title):
        frame = ttk.Frame(pages[destination])
        frame.grid(sticky="ew", pady=(0, gap * 2))
        frame.columnconfigure(0, weight=1)
        ttk.Label(frame, text=title, style="Section.TLabel").grid(sticky="w", pady=(0, gap))
        return frame

    def hint(parent, message):
        label = ttk.Label(parent, text=message, style="Status.TLabel")
        panel.wrap(label)
        label.grid(sticky="ew", pady=(0, gap))

    def run_action(command):
        # Let file pickers, confirmations and the layout editor handle Escape while they are open.
        panel.set_escape_hotkey(False)
        try:
            command()
        finally:
            if controls.winfo_viewable() and child.poll() is None and requested is None:
                panel.set_escape_hotkey(True)

    def action(parent, text, command, *, style="TButton"):
        button = ttk.Button(parent, text=text, command=lambda: run_action(command), style=style)
        button.grid(sticky="w", pady=(0, gap))
        return button

    def switch(parent, label, variable, command=None):
        control = ttk.Checkbutton(parent, text=label, variable=variable, style="Switch.TCheckbutton",
                                  command=(lambda: run_action(command)) if command else None)
        control.grid(sticky="w", pady=(0, gap))
        return control

    def action_row(parent, actions):
        row = ttk.Frame(parent)
        row.grid(sticky="ew")
        buttons = [ttk.Button(row, text=label, command=lambda command=command: run_action(command))
                   for label, command in actions]
        for column, button in enumerate(buttons):
            row.columnconfigure(column, weight=1)
            button.grid(row=0, column=column, sticky="ew", padx=(gap if column else 0, 0))
        required_width = sum(button.winfo_reqwidth() for button in buttons) + gap * (len(buttons) - 1)

        def reflow(event):
            stacked = event.width < required_width
            for index, button in enumerate(buttons):
                if stacked:
                    button.grid_configure(row=index, column=0, columnspan=len(buttons),
                                          padx=0, pady=(gap if index else 0, 0))
                else:
                    button.grid_configure(row=0, column=index, columnspan=1,
                                          padx=(gap if index else 0, 0), pady=0)

        row.bind("<Configure>", reflow)

    def recenter():
        win32event.SetEvent(bridge.recenter)

    tracking = section("Tracking & input", "Tracking")
    action(tracking, "Recenter", recenter)
    hint(tracking, "Look straight ahead, then select Recenter to set your neutral head position.")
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
            mode = section("Workspace", "Workspace mode")
            if hybrid_home:
                action(mode, "Switch to Window mode", switch_to_windows)
            action(mode, "Switch to Monitor mode", switch_to_monitors)
        else:
            mode = section("Workspace", "Workspace mode")
            action(mode, "Switch to Window mode", switch_to_windows)
        hint(mode, {
            "Monitor": "Monitor mode uses a separate Windows display for each monitor. Window mode keeps one desktop and puts apps in zones.",
            "Window": "Window mode keeps one desktop and puts apps in zones. Monitor mode gives each monitor its own Windows display.",
            "Hybrid": "Hybrid uses one virtual display as the Windows desktop and app zones around it. Window mode uses the physical desktop.",
        }[workspace_mode])
        hint(mode, "Switching modes can rearrange Windows desktops and open apps.")
    if layout_notice:
        for destination in ("Workspace", tutorial):
            notice = ttk.Label(pages[destination], text=layout_notice, style="Status.TLabel")
            panel.wrap(notice)
            notice.grid(sticky="ew", pady=(0, gap * 2))

    monitors = section("Workspace", "Window zones" if window_workspace else "Monitors")
    action(monitors, "Edit zone layout" if window_workspace else "Edit monitor layout", adjust, style="Apply.TButton")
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
        hint(monitors, "Import uses the saved monitor layout for this workspace. Click + to choose an app, or drag a window by its title bar to move it between zones. Use Alt-drag for windows without title bars.")
    if has_hinged_sides:
        switch(monitors, "Hinged sides", hinged, apply_hinges)
        hint(monitors, "Attaches Left and Right to Center. Move Center to reposition the group.")

    if not verify:
        layouts_path = ms.PATH.with_name("saved-layouts.json")
        layouts_section = section("Workspace", "Saved layouts")
        hint(layouts_section, "Select a saved layout to apply it. Save current layout creates a new preset from the active layout.")
        thumbnails = ttk.Frame(layouts_section)
        thumbnails.grid(sticky="ew")
        tiles = []
        screen_width = float(sys.argv[sys.argv.index("--screen-width")+1]) if "--screen-width" in sys.argv else .70

        def highlight_layout():
            current = ms.layout_snapshot(settings, devices)
            for entry, tile in zip(layouts, tiles):
                active = entry["panes"] == current
                tile.configure(style="Apply.TButton" if active else "TButton",
                               text=tile.layout_label + (" (current)" if active else ""))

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

        def update_layouts(candidate, focus_index):
            try:
                ms.save(candidate, destination=layouts_path)
            except OSError as error:
                panel.prompt("Saved layouts", str(error))
                return
            layouts[:] = candidate
            draw_layouts()
            (tiles[min(focus_index, len(tiles) - 1)] if tiles else save_layout_button).focus_set()

        def save_current_layout():
            current = ms.layout_snapshot(settings, devices)
            existing = next((i for i, entry in enumerate(layouts) if entry["panes"] == current), None)
            if existing is not None:
                tiles[existing].focus_set()
                return
            names = {entry["name"] for entry in layouts}
            number = next(i for i in range(1, len(layouts) + 2) if f"Layout {i}" not in names)
            update_layouts([*layouts, {"name": f"Layout {number}", "panes": current}], len(layouts))

        def edit_layout_name(layout, index):
            from tkinter import simpledialog
            name = simpledialog.askstring(
                "Rename layout", "Layout name", parent=controls, initialvalue=layouts[index]["name"])
            if name and name.strip():
                update_layouts([*layouts[:index], {"name": name.strip(), "panes": layout}, *layouts[index + 1:]], index)

        def draw_layouts():
            for tile in tiles:
                tile.master.destroy()
            tiles.clear()
            for index, entry in enumerate(layouts):
                layout = entry["panes"]
                label = entry["name"]
                image = ms.layout_thumbnail(thumbnails, layout, screen_width, panel.px(80), panel.px(45))
                card = ttk.Frame(thumbnails)
                tile = ttk.Button(card, text=label, image=image, compound="top",
                                  command=lambda layout=layout: run_action(lambda: apply_saved_layout(layout)))
                tile.layout_label = label
                tile.layout_image = image
                tile.bind("<Return>", lambda event: event.widget.invoke())
                tile.grid(sticky="ew", pady=(0, gap))
                action_row(card, (
                    ("Rename", lambda layout=layout, index=index: edit_layout_name(layout, index)),
                    ("Remove", lambda index=index: update_layouts(layouts[:index] + layouts[index + 1:], index)),
                ))
                tiles.append(tile)
            reflow_layouts(thumbnails.winfo_width())
            highlight_layout()

        def reflow_layouts(width):
            if tiles:
                tile_width = max(tile.master.winfo_reqwidth() for tile in tiles)
                columns = max(1, min(3, width // (tile_width + gap)))
                for index, tile in enumerate(tiles):
                    row, column = divmod(index, columns)
                    tile.master.grid(row=row, column=column, sticky="nsew", padx=(0, gap), pady=(0, gap))

        thumbnails.bind("<Configure>", lambda event: reflow_layouts(event.width))
        save_layout_button = action(layouts_section, "Save current layout", save_current_layout)
        try:
            layouts = ms.load_layouts(layouts_path)
        except (OSError, ValueError) as error:
            layouts = []
            save_layout_button.state(["disabled"])
            status = ttk.Label(layouts_section, text=str(error), style="Error.TLabel")
            panel.wrap(status)
            status.grid(sticky="ew")
        else:
            draw_layouts()

    visibility = section("Tracking & input", "Camera visibility")
    camera_enabled = tk.BooleanVar(controls, auto_hide)
    switch(visibility, "Camera auto-hide", camera_enabled,
           lambda: set_camera_visibility(camera_enabled.get(), manual_reveal))
    reveal_options = ("When I return", "Any key or click")
    reveal_choice = tk.StringVar(controls)
    ttk.Label(visibility, text="Show again").grid(sticky="w")
    reveal_selector = ttk.Combobox(visibility, values=reveal_options, textvariable=reveal_choice)
    reveal_selector.grid(sticky="ew", pady=(0, gap))
    reveal_selector.bind("<<ComboboxSelected>>", lambda _: run_action(
        lambda: set_camera_visibility(auto_hide, reveal_choice.get() == reveal_options[1])))
    hint(visibility, "After auto-hide, choose whether your return or a key press or click brings the workspace back.")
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

    display_section = section("Displays & performance", "Displays")
    physical_status = ttk.Label(display_section, text=f"Physical output · {display_mode_text(output)}",
                                style="Status.TLabel")
    panel.wrap(physical_status)
    physical_status.grid(sticky="w", pady=(0, gap))
    for role, device in devices.items():
        is_display = not window_workspace or role == hybrid_home
        detail = display_mode_text(device) if is_display else "Window zone"
        row = ttk.Frame(display_section)
        row.grid(sticky="ew", pady=(gap, 0))
        row.columnconfigure(0, weight=1)
        description = ttk.Frame(row)
        description.grid(row=0, column=0, sticky="w")
        ttk.Label(description, text=role).grid(sticky="w")
        ttk.Label(description, text=detail, style="Status.TLabel").grid(sticky="w")
        tab = "Display" if is_display else "Source"
        ttk.Button(row, text="Display mode" if is_display else "Source",
                   command=lambda role=role, tab=tab: run_action(lambda: adjust(role, tab))).grid(
                       row=0, column=1, sticky="e", padx=(gap, 0))

    overlay = section("Displays & performance", "On-screen display")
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
    performance_apply = None
    priority_roles = ["Center", *(role for role in devices if role != "Center")]
    last_performance = None
    fps_overlay_visible = None

    def refresh_performance():
        nonlocal fps_overlay_visible, last_performance
        if active_page != "Displays & performance":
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
                configured = f"{center_fps_goal} FPS" if center_fps_goal else "Off"
                role = priority_roles[index] if 0 <= index < len(priority_roles) else "Waiting for projector"
                priority = f"{role} · {effective} FPS" if effective else (role if center_fps_goal else "Off")
                priority_status.set(priority)
                saved_goal_status.set(configured)

    if not window_workspace:
        performance = section("Displays & performance", "Adaptive FPS")
        display_section.grid_configure(row=1)
        overlay.grid_configure(row=2)
        performance.grid_configure(row=0)
        priority_status = tk.StringVar(controls)
        saved_goal_status = tk.StringVar(controls)
        readouts = ttk.Frame(performance)
        readouts.grid(sticky="ew", pady=(0, gap * 2))
        for index, (label, value) in enumerate((("Current target", priority_status),
                                                ("Saved Center goal", saved_goal_status))):
            ttk.Label(readouts, text=label, style="Status.TLabel").grid(row=index, column=0, sticky="w", padx=(0, gap * 2))
            ttk.Label(readouts, textvariable=value, style="Section.TLabel" if index == 0 else "TLabel").grid(
                row=index, column=1, sticky="w")
        enabled = tk.BooleanVar(controls, bool(center_fps_goal))
        switch(performance, "Enable adaptive FPS", enabled)
        goal_row = ttk.Frame(performance)
        goal_row.grid(sticky="w", pady=(gap, gap))
        ttk.Label(goal_row, text="Center goal").pack(side="left", padx=(0, gap))
        goal_entry = ttk.Entry(goal_row, width=6)
        goal_entry.insert(0, str(center_fps_goal or 165))
        goal_entry.pack(side="left")
        ttk.Label(goal_row, text="FPS").pack(side="left", padx=(gap, 0))
        follow = tk.BooleanVar(controls, fps_follow_active)
        ttk.Radiobutton(performance, text="Always prioritize Center", value=False, variable=follow).grid(sticky="w")
        ttk.Radiobutton(performance, text="Follow the active app", value=True, variable=follow).grid(sticky="w")
        hint(performance, "Center uses your saved goal, up to its refresh limit. With Follow the active app, a focused side display targets its own refresh limit. VRM can slow the other displays to help reach that target.")
        hint(performance, "Enter 30–360 FPS and select Apply to save the goal and priority together.")

        def apply_performance():
            nonlocal center_fps_goal, fps_follow_active, last_performance
            try:
                goal = int(goal_entry.get().strip()) if enabled.get() else 0
                if enabled.get() and not 30 <= goal <= 360:
                    raise ValueError()
                ms.save({"center_goal": goal, "follow_active": follow.get()}, destination=performance_path)
            except ValueError:
                panel.prompt("Priority FPS goal", "Enter a whole number from 30 to 360 FPS.")
                goal_entry.focus_set()
                return
            except OSError as error:
                panel.prompt("Performance settings", str(error))
                return
            center_fps_goal = goal
            fps_follow_active = follow.get()
            last_performance = None
            try:
                if not (hwnd := projector_window()):
                    raise OSError("The projector is unavailable.")
                gui.PostMessage(hwnd, 0x8074, goal, int(fps_follow_active))
            except (OSError, pywintypes.error):
                panel.prompt("Performance settings", "Settings were saved. Restart the workspace to apply them.")
            refresh_performance()

        performance_apply = ttk.Button(panel.footer, text="Apply performance settings", style="Apply.TButton",
                                       command=lambda: run_action(apply_performance))
        performance_apply.grid(row=0, column=0, sticky="ew", padx=(0, gap))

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

    shortcuts = section("Tracking & input", "Shortcuts")
    shortcut_hint = ttk.Label(shortcuts, text="Escape closes settings or cancels layout edits. Ctrl+Alt+F12 closes the workspace.",
                              style="Status.TLabel")
    panel.wrap(shortcut_hint)
    shortcut_hint.grid(sticky="ew")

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
        source = ("Wallpaper Engine" if saved_wallpaper.get("path") or saved_wallpaper.get("follow_display") else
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

    from win32com.shell import shell, shellcon
    startup_path = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_STARTUP, None, 0)) / "VRM.lnk"

    def update_startup_button():
        startup_enabled.set(startup_path.is_file())

    def set_startup():
        try:
            set_startup_shortcut(startup_path, startup_enabled.get())
        except (OSError, pywintypes.com_error) as error:
            panel.prompt("Start with Windows", str(error))
        update_startup_button()

    startup = section("General", "Startup")
    startup_enabled = tk.BooleanVar(controls)
    switch(startup, "Start with Windows", startup_enabled, set_startup)
    update_startup_button()
    panel.footer.columnconfigure(0, weight=1)
    close_settings = ttk.Button(panel.footer, text="Close settings", command=dismiss)
    close_settings.grid(row=0, column=1, sticky="e")
    recovery_section = section("General", "Desktop recovery")
    recovery_hint = ttk.Label(recovery_section, text="Restore physical desktop closes the workspace and returns Windows to its prior display layout.",
                              style="Status.TLabel")
    panel.wrap(recovery_hint)
    recovery_hint.grid(sticky="ew", pady=(0, gap))
    action(recovery_section, "Restore physical desktop", close)

    try_tracking = section(tutorial, "1. Try head tracking")
    hint(try_tracking, "Face the screen and select Recenter. Close Settings, then lean gently left or right "
                       "to see the workspace respond. Reopen Settings from the VRM tray icon to continue.")
    action(try_tracking, "Recenter", recenter)

    try_layout = section(tutorial, "2. Preview a new layout")
    surface = "zone" if window_workspace else "monitor"
    hint(try_layout, f"In the layout editor, drag a {surface} to move it or drag a corner to resize it. "
                     "Try Curvature under Placement. Select Apply layout to keep your changes or Cancel to discard them.")
    action(try_layout, f"Edit {surface} layout", adjust)

    try_apps = section(tutorial, "3. Move an app")
    if window_workspace:
        desktop = "virtual home display" if hybrid_home else "main desktop zone"
        hint(try_apps, f"Close Settings and open an app on the {desktop}. Click + in an empty zone and select "
                       "the app. Ctrl+click a filled zone to pick a different app, or drag its title bar to move it.")
        if len(devices) == 1:
            hint(try_apps, "Use Add zone in the layout editor if your layout only has the desktop.")
    else:
        hint(try_apps, "Close Settings and open an app. Drag its title bar from one VRM monitor to another.")
        if len(devices) == 1 and not verify:
            hint(try_apps, "Use Add monitor in the layout editor if your layout only has one monitor.")

    explore = section(tutorial, "4. Explore more")
    hint(explore, "Pick a workspace background in Appearance. " + (
        "In Tracking & input, turn on Enable hand gestures and choose Calibrate pointing to try hand controls."
        if window_workspace else
        "In Displays & performance, turn on Show FPS overlay to see how often each monitor updates."
    ))
    hint(explore, "Use Close workspace in the VRM tray menu, or press Ctrl+Alt+F12, to return to your physical desktop.")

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
                                     "VRM_POSE_PROFILE": str(profile),
                                     "VRM_WINDOW_HANDS": "1" if window_workspace else "0",
                                     "VRM_DESKTOP_ZONE_ASPECT": str(desktop_aspect),
                                     "VRM_FIXED_HOME_ZONE": hybrid_home or "",
                                     "VRM_ACTIVE_ROLES": ",".join(devices)})
        exe = projector_exe or HERE.parents[1] / "bin/Vrm.exe"
        if projector_exe is None and not exe.exists():
            exe = HERE.parents[1] / "bin/Release/net10.0-windows10.0.26100.0/Vrm.exe"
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
                                      "VRM_CENTER_FPS_GOAL": str(center_fps_goal),
                                      "VRM_FPS_FOLLOW_ACTIVE": str(int(fps_follow_active)),
                                      "VRM_ACTIVE_ROLES": ",".join(devices),
                                      "VRM_MANUAL_DESKTOP_POSITIONS": ",".join(name for role, name in devices.items()
                                          if settings[role]["desktop_x"] is not None or settings[role]["desktop_y"] is not None),
                                      "VRM_WINDOW_MONITORS": "" if verify or window_workspace else json.dumps(devices),
                                      "VRM_ZONE_HOST": str(window_workspace.manager.hwnd) if window_workspace else "0",
                                      "VRM_HOME_ZONE_INDEX": str(list(devices).index(hybrid_home)) if hybrid_home else "0",
                                      "VRM_SETTINGS_EVENT": channel + "-settings",
                                      "VRM_RESTART_EVENT": channel + "-restart",
                                      "VRM_RECENTER_EVENT": channel + "-recenter",
                                      "VRM_WORKSPACE_READY_EVENT": channel + "-ready"},
                                 stderr=subprocess.STDOUT if render_log else sys.stderr)
        pose.stdout.close()
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  Projector PID {child.pid}, "
              f"pose tracker PID {pose.pid}, output {output}, sources {devices}", flush=True)
        if saved_wallpaper.get("follow_display") is True:
            sync_wallpaper(time.monotonic())
        elif saved_wallpaper:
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
        if child.poll() is None:
            controls.mainloop()
        if child.wait():
            pose_code = pose.poll()
            print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  Projector exited with code {child.returncode}, "
                  f"pose tracker status: {pose_code if pose_code is not None else 'running'}",
                  file=sys.stderr, flush=True)
            if win32event.WaitForSingleObject(ready_event, 0) != 0:
                raise PreviewStartupError("The projector stopped before all monitors supplied a frame.")
            raise RuntimeError("Desktop preview stopped unexpectedly")
    finally:
        if window_workspace:
            window_workspace.detach()
        panel.set_escape_hotkey(False)
        if child and child.poll() is None:
            close()
            try:
                child.wait(5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        if pose:
            if pose.poll() is None:
                pose.terminate()
            pose.wait()
        if verification is not None:
            # The projector closed before poll collected a verdict. Only a
            # verifier already finished at teardown can certify this session.
            verification_code = verification.poll()
            try:
                verification.wait(timeout=8)
            except subprocess.TimeoutExpired:
                verification.terminate()
                verification.wait()
        if render_log:
            render_log.close()
        if results:
            results.close()
        try:
            stop_wallpaper()
        finally:
            bridge.close()
            settings_event.Close()
            restart_event.Close()
            ready_event.Close()
            controls.destroy()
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


def launch(first_run=None):
    global shutdown_event
    USER.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    watching = sys.argv[1:2] == ["--watch"]
    restoring = sys.argv[1:] == ["--restore"]
    at_login = sys.argv[1:] == ["--recover-pending"]
    if watching:
        recovery.wait_for_host(int(sys.argv[2]))
    mutex = win32event.CreateMutex(None, False, recovery.MUTEX)
    shutdown_event = win32event.CreateEvent(None, True, False, recovery.STOP)
    acquired = False
    try:
        result = win32event.WaitForSingleObject(mutex, 0)
        if result == win32event.WAIT_TIMEOUT and restoring:
            win32event.SetEvent(shutdown_event)
            result = win32event.WaitForSingleObject(mutex, 30000)
        acquired = result in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED)
        if not acquired:
            if watching or at_login:
                return
            raise RuntimeError("A VRM session is still running. Close it or use Restore physical desktop.")
        if watching and (not recovery.PATH.exists() or
                json.loads(recovery.PATH.read_text(encoding="utf-8"))["id"] != sys.argv[3]):
            return
        win32event.ResetEvent(shutdown_event)
        try:
            recovery.restore(sys.modules[__name__])
        except Exception as error:
            # Windows removes a RunOnce value before invoking it. If the
            # monitor is still disconnected, retain automatic recovery on
            # the next login as well as the existing manual restore action.
            if at_login and recovery.PATH.exists():
                try:
                    recovery.login_recovery(True)
                except OSError as registry_error:
                    error.add_note(f"Could not rearm login recovery: {registry_error}")
            raise
        if not (watching or restoring or at_login):
            args = sys.argv[1:]
            mode_path = ms.PATH.with_name("workspace-mode.json")
            mode = ms.load_preference(mode_path, "monitor")
            if "--window-mode" in args:
                mode = "window"
            if "--hybrid-mode" in args:
                mode = "hybrid"
            if any(flag in args for flag in ("--monitor-mode", "--verify-refresh", "--center-only", "--isolated-adapters")):
                mode = "monitor"
            args = [arg for arg in args if arg not in ("--window-mode", "--monitor-mode", "--hybrid-mode")]
            from window_zones import WindowModeChange

            transition = None
            from_window = False
            notice = ""
            while True:
                sys.argv[1:] = args
                if script := os.environ.get("VRM_PREPARE_MONITOR"):
                    subprocess.run(["powershell.exe", "-NoProfile", "-File", script, "-PrepareMonitor"],
                                   creationflags=subprocess.CREATE_NO_WINDOW, check=True)
                if mode == "window":
                    from window_zones import run
                    sys.argv[1:] = [a for a in args if a != "--persistent-adapters"]
                    width = float(args[args.index("--screen-width")+1]) if "--screen-width" in args else .70
                    resume = {"workspace": transition.workspace} if transition else {}
                    result = run(shutdown_event, width, lambda: ms.save("window", destination=mode_path), notice, **resume)
                    from_window = True
                    notice = ""
                else:
                    try:
                        if first_run:
                            first_run()
                        if mode == "hybrid":
                            result = session(lambda: ms.save("hybrid", destination=mode_path), hybrid=True,
                                             workspace=transition.workspace if transition else None,
                                             home=transition.home if transition else None)
                        else:
                            result = session(lambda: ms.save("monitor", destination=mode_path))
                    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError, pywintypes.error) as error:
                        if not from_window or recovery.PATH.exists():
                            raise
                        notice = f"{'Hybrid' if mode == 'hybrid' else 'Monitor'} mode could not start. {error}"
                        print(notice, file=sys.stderr, flush=True)
                        mode = "window"
                        continue
                    from_window = False
                transition = result if isinstance(result, WindowModeChange) else None
                next_mode = transition.mode if transition else result
                if next_mode == "restart":
                    if win32event.WaitForSingleObject(shutdown_event, 0) == 0:
                        break
                    continue
                mode = next_mode
                if mode not in ("window", "monitor", "hybrid"):
                    break
    finally:
        if acquired:
            win32event.ReleaseMutex(mutex)
        shutdown_event.Close()
        shutdown_event = None
        mutex.Close()


def session(on_ready=None, *, hybrid=False, workspace=None, home=None):
    USER.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    current = displays()
    groups = virtual_groups()
    permanent = persistent_groups(groups)
    base = set(groups) - set(permanent)
    if len(base) != 1:
        raise RuntimeError("Expected one center virtual adapter alongside any configured VRM side adapters.")
    key = base.pop()
    original_heads = groups[key]
    uses_persistent = len(permanent) >= 2 and any(f in sys.argv for f in ("--persistent-adapters", "--isolated-adapters"))
    output = physical_output(current, groups, allow_active_virtual=uses_persistent)
    if len(original_heads) < (1 if hybrid else 3) and not uses_persistent:
        raise RuntimeError("Three installed virtual outputs and one active physical output are required.")
    isolated = "--isolated-adapters" in sys.argv
    require_permanent = "--persistent-adapters" in sys.argv
    if require_permanent:
        sys.argv.remove("--persistent-adapters")
        if len(permanent) < 2 and not hybrid:
            raise RuntimeError("Run Setup-VrmPersistentAdapters.ps1 once before launching persistent fast mode.")
    if isolated:
        sys.argv.remove("--isolated-adapters")
    verify = "--verify-refresh" in sys.argv
    if verify:
        sys.argv.remove("--verify-refresh")
    center_only = "--center-only" in sys.argv
    if center_only:
        sys.argv.remove("--center-only")
        if isolated or require_permanent:
            raise RuntimeError("A center-only test uses the installed adapter directly.")
    physical = api.EnumDisplaySettings(output, -1)
    windows = snapshot_windows()
    pointer = api.GetCursorPos()
    recovery.write(output, groups, physical, pointer)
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
            return run_layout(output, layout_heads, verify, on_ready)
    finally:
        recovery.restore(sys.modules[__name__], windows)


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
    # Only detach sources once Windows accepts the physical primary mode.
    if attempt(output, stage, output, physical, True):
        for name, mode in original.items():
            mode.Fields = con.DM_POSITION | con.DM_PELSWIDTH | con.DM_PELSHEIGHT
            mode.Position_x = mode.Position_y = mode.PelsWidth = mode.PelsHeight = 0
            attempt(name, stage, name, mode)
        attempt("commit display modes", commit)

    def restore_window(hwnd, pid, placement):
        if gui.IsWindow(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == pid:
            gui.SetWindowPlacement(hwnd, placement)

    for hwnd, pid, placement in windows:
        attempt(f"window {hwnd}", restore_window, hwnd, pid, placement)
    try:
        api.SetCursorPos(pointer)
    except pywintypes.error as error:
        # A desktop can reject cursor input while still accepting display modes.
        # Replaying the entire topology on every launch cannot restore that input.
        print(f"Windows declined cursor restoration: {error}", file=sys.stderr, flush=True)
    if errors:
        raise RuntimeError("Incomplete workspace restoration: " + "; ".join(errors))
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


def apply_layout(output, devices, settings):
    rects = native_rects(settings, devices)
    physical = api.EnumDisplaySettings(output, -1)
    rightmost = max(rects, key=lambda r: rects[r][2])
    positions = {output: (rects[rightmost][2], rects[rightmost][1])}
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
    for name in displays():
        if name != output and name not in heads:
            if name not in {n for group in virtual_groups().values() for n in group}:
                raise RuntimeError(f"Unexpected physical output appeared: {name}")
            detach(name)
    for name in (heads[0], output, *heads[1:]):
        x,y = positions[name]
        mode = modes[name]
        mode.Position_x, mode.Position_y = x,y
        mode.Fields = con.DM_POSITION
        if name != output:
            mode.Fields |= con.DM_PELSWIDTH | con.DM_PELSHEIGHT | con.DM_DISPLAYORIENTATION | con.DM_DISPLAYFREQUENCY
        stage(name, mode, name == heads[0])
    commit()


def configure(output, selected_slots, settings):
    # PnP can renumber a new adapter's GDI outputs during the first mode change.
    # Resolve its registry slot again if the topology changes while settling.
    for attempt in range(4):
        groups = virtual_groups()
        try:
            devices = {role: groups[key][i] for role, (key, i) in selected_slots.items()}
        except (KeyError, IndexError):
            time.sleep(.5)
            continue
        center = devices["Center"]
        try:
            apply_layout(output, devices, settings)
        except (pywintypes.error, RuntimeError):
            if attempt == 3 or virtual_groups() == groups:
                raise
            continue
        rects = native_rects(settings, devices)
        expected = {name: rects[role] for role, name in devices.items()}
        for _ in range(8):
            time.sleep(.25)
            active = displays()
            if (set(active) != {*devices.values(), output} or not active[center]["Flags"] & 1 or
                    any(active[name]["Monitor"] != rect for name, rect in expected.items())):
                break
        else:
            break
    else:
        raise RuntimeError("Windows did not retain the requested monitor layout.")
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


def run_layout(output, heads, verify=False, on_ready=None):
    groups = virtual_groups()
    slots = {name: (key, i) for key, names in groups.items() for i, name in enumerate(names)}
    available = [slots[name] for name in heads]
    if len(heads) >= len(ms.ROLES):
        # Allocate one output per adapter first, then use spares on side adapters.
        keys = tuple(dict.fromkeys(key for key, _ in available[1:] + available[:1]))
        available.extend(slots[name] for key in keys for name in groups[key] if name not in heads)
    capacity = min(len(available), len(ms.ALL_ROLES))
    available = dict(zip(ms.ALL_ROLES, available))
    base_slots = {role: available[role] for role in ms.ROLES if role in available}
    layout_notice = None
    try:
        settings = ms.load()
    except (ValueError, TypeError, KeyError, OSError):
        if verify:
            raise
        settings = ms.defaults()
        layout_notice = "Your saved layout could not be loaded. Apply a layout to replace it."
    selected_slots = {role: available[role] for role in active_roles(settings, capacity)}
    if verify and len(heads) > 1:
        missing = set(active_roles(settings, len(ms.ALL_ROLES))) - selected_slots.keys()
        if missing:
            raise RuntimeError("Cannot verify the saved layout. Unavailable monitors: " + ", ".join(sorted(missing)))
    try:
        devices, active = configure(output, selected_slots, settings)
    except (ValueError, RuntimeError, pywintypes.error):
        if verify or settings == ms.defaults():
            raise
        settings = ms.defaults()
        selected_slots = base_slots
        devices, active = configure(output, selected_slots, settings)
        layout_notice = "Using a temporary default layout. Your saved layout is preserved."
    rollback = None
    reopen = None
    while True:
        try:
            request = run_preview(devices, output, verify, settings, layout_notice, capacity, reopen,
                                  (lambda: ms.save(settings)) if rollback else (None if verify else on_ready))
            on_ready = None
        except PreviewStartupError as error:
            if verify:
                raise
            if rollback is not None:
                selected_slots, settings = rollback
            elif selected_slots.keys() - base_slots.keys():
                selected_slots = {role: slot for role, slot in selected_slots.items() if role in base_slots}
            else:
                raise
            devices, _ = configure(output, selected_slots, settings)
            rollback = None
            reopen = None
            layout_notice = f"The previous monitor layout was restored. {error}"
            continue
        rollback = None
        layout_notice = None
        if request is None:
            break
        if request in ("window", "restart"):
            return request
        candidate, reopen = request
        next_slots = (selected_slots if verify and not reopen else
                      {role: available[role] for role in active_roles(candidate, capacity)})
        try:
            devices, _ = configure(output, next_slots, candidate)
            rollback = selected_slots, settings
            settings = candidate
            selected_slots = next_slots
        except (ValueError, RuntimeError, OSError, pywintypes.error) as error:
            devices, _ = configure(output, selected_slots, settings)
            reopen = None
            layout_notice = f"The previous layout was restored. {error}"
        verify = False


if __name__ == "__main__":
    sys.modules.setdefault("desktop_session", sys.modules[__name__])
    launch()
