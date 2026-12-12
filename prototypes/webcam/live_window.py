"""Windows Graphics Capture and native click delivery for the owned test app."""

import ctypes
from pathlib import Path
import subprocess
import sys
import time

import cv2
import win32con
import win32gui
import win32process


ROOT = Path(__file__).resolve().parents[2]
CAPTURE_PACKAGES = ROOT / "bin/webcam/python"
TEST_APP = ROOT / "bin/Release/net10.0-windows10.0.26100.0/Vrm.exe"
TEST_TITLE = "VRM Live App Test"


class LiveWindow:
    def __init__(self, window=None):
        ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        sys.path.insert(0, str(CAPTURE_PACKAGES))
        try:
            from windows_capture import WindowsCapture
        except ImportError as error:
            raise RuntimeError("Window capture is unavailable. Run Start-VrmWebcam.ps1 -LiveApp.") from error

        self.process = None
        self.window = window or 0
        self.owner = win32process.GetWindowThreadProcessId(window)[1] if window else None
        if not window:
            if not TEST_APP.is_file():
                raise RuntimeError("Build Vrm.csproj in Release before starting the live app test.")
            self.process = subprocess.Popen([str(TEST_APP), "--panel-test-app"], creationflags=subprocess.CREATE_NO_WINDOW)
        self.frame = None
        self.closed = False
        self.control = None
        try:
            deadline = time.monotonic() + 5
            while not self.window and self.process.poll() is None and time.monotonic() < deadline:
                win32gui.EnumWindows(self.find_window, None)
                if not self.window:
                    time.sleep(0.04)
            if not self.window:
                raise RuntimeError("The Windows test app did not open a visible window.")

            self.capture = WindowsCapture(window_hwnd=self.window, cursor_capture=False, secondary_window=False)

            @self.capture.event
            def on_frame_arrived(frame, _control):
                self.frame = cv2.cvtColor(frame.frame_buffer, cv2.COLOR_BGRA2BGR)

            @self.capture.event
            def on_closed():
                self.closed = True

            self.control = self.capture.start_free_threaded()
            deadline = time.monotonic() + 5
            while self.frame is None and not self.control.is_finished() and time.monotonic() < deadline:
                time.sleep(0.04)
            if self.frame is None:
                raise RuntimeError("Windows Graphics Capture returned no frames from the test app.")
            print(f"Capturing HWND {self.window} at {self.frame.shape[1]}x{self.frame.shape[0]}.", flush=True)
        except BaseException:
            self.close()
            raise

    def find_window(self, window, _):
        if (win32gui.IsWindowVisible(window) and win32gui.GetWindowText(window) == TEST_TITLE
                and win32process.GetWindowThreadProcessId(window)[1] == self.process.pid):
            self.window = window
        return True

    def click(self, x, y):
        if self.closed or not win32gui.IsWindow(self.window):
            return False
        if self.process is None:
            if win32process.GetWindowThreadProcessId(self.window)[1] != self.owner:
                return False
            rect = (ctypes.c_long * 4)()
            if ctypes.windll.dwmapi.DwmGetWindowAttribute(self.window, 9, ctypes.byref(rect), 16):
                rect = win32gui.GetWindowRect(self.window)
            left, top, right, bottom = rect
            height, width = self.frame.shape[:2]
            screen_point = (left + round(x * (right-left)/width), top + round(y * (bottom-top)/height))
            target = self.window
            while True:
                point = win32gui.ScreenToClient(target, screen_point)
                if not win32gui.PtInRect(win32gui.GetClientRect(target), point):
                    return False
                child = win32gui.ChildWindowFromPointEx(target, point, 7)
                if not child or child == target:
                    break
                target = child
            position = (point[1] << 16) | (point[0] & 0xffff)
            win32gui.PostMessage(target, win32con.WM_MOUSEMOVE, 0, position)
            win32gui.PostMessage(target, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, position)
            win32gui.PostMessage(target, win32con.WM_LBUTTONUP, 0, position)
            return True
        _, _, width, height = win32gui.GetClientRect(self.window)
        if not (0 <= x < width and 0 <= y < height):
            return False
        position = (y << 16) | x
        win32gui.PostMessage(self.window, win32con.WM_LBUTTONUP, 0, position)
        return True

    def close(self):
        try:
            if self.control is not None and not self.control.is_finished():
                self.control.stop()
        finally:
            self.close_app()

    def close_app(self):
        if self.process is None or self.process.poll() is not None:
            return
        if self.window and win32gui.IsWindow(self.window):
            win32gui.PostMessage(self.window, win32con.WM_CLOSE, 0, 0)
            try:
                self.process.wait(timeout=2)
                return
            except subprocess.TimeoutExpired:
                pass
        self.process.terminate()
        self.process.wait(timeout=2)


def choose_windows():
    import tkinter as tk
    from tkinter import ttk, messagebox

    choices = {}
    def collect(hwnd, _):
        title = win32gui.GetWindowText(hwnd).strip()
        if (title and win32gui.IsWindowVisible(hwnd) and not win32gui.IsIconic(hwnd)
                and not win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE) & win32con.WS_EX_TOOLWINDOW):
            choices[f"{title}  [{hwnd}]"] = hwnd
        return True
    win32gui.EnumWindows(collect, None)
    root = tk.Tk()
    from workspace_styles import theme
    theme(root)
    root.title("Choose VRM windows")
    selections = []
    result = []
    for i, name in enumerate(("Left", "Center", "Right")):
        ttk.Label(root, text=name).grid(row=i, column=0, padx=12, pady=8)
        box = ttk.Combobox(root, values=sorted(choices), state="readonly", width=62)
        box.grid(row=i, column=1, padx=12, pady=8)
        selections.append(box)
    def apply():
        selected = [choices.get(box.get()) for box in selections]
        if None in selected or len(set(selected)) != 3:
            messagebox.showinfo("Choose windows", "Select three different windows.", parent=root)
            return
        result.extend(selected)
        root.destroy()
    ttk.Button(root, text="Open workspace", command=apply, style="Apply.TButton").grid(row=3, column=1, sticky="e", padx=12, pady=12)
    root.mainloop()
    return result


def monitor_worker(device, bounds, shared, sequence, ready, stop):
    """Keep blocking native frame callbacks off the compositor's Python thread."""
    import win32api
    import numpy as np
    sys.path.insert(0, str(CAPTURE_PACKAGES))
    from windows_capture import WindowsCapture

    ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    monitors = [win32api.GetMonitorInfo(handle) for handle, _, _ in win32api.EnumDisplayMonitors()]
    index = next(i for i, info in enumerate(monitors, 1) if info["Device"] == device)
    l, t, r, b = bounds
    pixels = np.frombuffer(shared, dtype=np.uint8).reshape(b-t, r-l, 4)
    capture = WindowsCapture(monitor_index=index, cursor_capture=True, draw_border=False)

    @capture.event
    def on_frame_arrived(frame, control):
        if frame.frame_buffer.shape != pixels.shape:
            stop.set()
            return
        with sequence.get_lock():
            np.copyto(pixels, frame.frame_buffer)
            sequence.value += 1
        ready.set()

    @capture.event
    def on_closed():
        stop.set()

    control = capture.start_free_threaded()
    try:
        while not stop.wait(.1) and not control.is_finished():
            pass
    finally:
        if not control.is_finished():
            control.stop()


class LiveMonitor:
    def __init__(self, device):
        import multiprocessing as mp
        import win32api
        import numpy as np
        sys.path.insert(0, str(CAPTURE_PACKAGES))
        self.bounds = next(info["Monitor"] for h, _, _ in win32api.EnumDisplayMonitors()
                           if (info := win32api.GetMonitorInfo(h))["Device"] == device)
        l, t, r, b = self.bounds
        self.shared = mp.RawArray("B", (r-l)*(b-t)*4)
        self.pixels = np.frombuffer(self.shared, dtype=np.uint8).reshape(b-t, r-l, 4)
        self.sequence = mp.Value("Q", 0)
        self.previous = 0
        self.image = None
        ready = mp.Event()
        self.stop = mp.Event()
        self.worker = mp.Process(target=monitor_worker, daemon=True,
                                 args=(device, self.bounds, self.shared, self.sequence, ready, self.stop))
        self.worker.start()
        if not ready.wait(8):
            self.close()
            raise RuntimeError(f"Monitor capture did not start for {device}")
        print(f"Capturing desktop {device} at {self.bounds}.", flush=True)

    @property
    def closed(self):
        return self.stop.is_set() or not self.worker.is_alive()

    @property
    def frame(self):
        with self.sequence.get_lock():
            if self.previous != self.sequence.value:
                self.image = self.pixels.copy()
                self.previous = self.sequence.value
        return self.image

    def close(self):
        self.stop.set()
        self.worker.join(2)
        if self.worker.is_alive():
            self.worker.terminate()
            self.worker.join()
