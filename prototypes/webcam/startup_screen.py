"""Nonactivating startup cover. Its message loop stays responsive during display changes."""
import ctypes
import threading
import time
import traceback

import pywintypes
import win32api as api
import win32con as con
import win32gui as gui


class StartupScreen:
    def __init__(self, device):
        self.device = device
        self.stopped = threading.Event()
        self.shown = threading.Event()
        self.thread = threading.Thread(target=self._run, name="VRM startup screen", daemon=True)

    def start(self):
        self.thread.start()
        self.shown.wait(2)

    def close(self):
        self.stopped.set()
        if self.thread.is_alive():
            self.thread.join(2)

    def _run(self):
        ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        brush = gui.CreateSolidBrush(api.RGB(17, 22, 30))
        track = gui.CreateSolidBrush(api.RGB(49, 60, 74))
        accent = gui.CreateSolidBrush(api.RGB(117, 201, 223))
        font = gui.LOGFONT()
        font.lfFaceName, font.lfWeight = "Segoe UI", 600
        label = None
        bar = None

        def paint(hwnd, msg, wp, lp):
            if msg == con.WM_PAINT:
                dc, ps = gui.BeginPaint(hwnd)
                try:
                    rect = gui.GetClientRect(hwnd)
                    gui.FillRect(dc, rect, brush)
                    old = gui.SelectObject(dc, label or gui.GetStockObject(con.DEFAULT_GUI_FONT))
                    try:
                        gui.SetBkMode(dc, con.TRANSPARENT)
                        gui.SetTextColor(dc, api.RGB(236, 242, 249))
                        gui.DrawText(dc, "Starting VRM…", -1, rect,
                                     con.DT_CENTER | con.DT_VCENTER | con.DT_SINGLELINE)
                    finally:
                        gui.SelectObject(dc, old)
                    if bar:
                        x, y, right, bottom = bar
                        gui.FillRect(dc, bar, track)
                        width = (right-x)//4
                        offset = round((right-x-width) * abs((time.monotonic() % 2) - 1))
                        gui.FillRect(dc, (x+offset, y, x+offset+width, bottom), accent)
                finally:
                    gui.EndPaint(hwnd, ps)
                return 0
            if msg == con.WM_MOUSEACTIVATE:
                return con.MA_NOACTIVATE
            return gui.DefWindowProc(hwnd, msg, wp, lp)

        cls = gui.WNDCLASS()
        cls.hInstance = api.GetModuleHandle(None)
        cls.lpszClassName = "VRMStartupCover"
        cls.lpfnWndProc = paint
        atom = hwnd = None
        try:
            atom = gui.RegisterClass(cls)
            hwnd = gui.CreateWindowEx(con.WS_EX_NOACTIVATE | con.WS_EX_TOOLWINDOW,
                                      atom, "", con.WS_POPUP, 0, 0, 1, 1, 0, 0, cls.hInstance, None)
            previous = None
            while not self.stopped.is_set():
                gui.PumpWaitingMessages()
                try:
                    rect = next((bounds for handle, _, bounds in api.EnumDisplayMonitors()
                                 if api.GetMonitorInfo(handle)["Device"] == self.device), None)
                    if rect != previous:
                        if rect:
                            x, y, right, bottom = rect
                            w, h = right-x, bottom-y
                            scale = max(1, h / 1080)
                            font.lfHeight = -round(30 * scale)
                            if label:
                                gui.DeleteObject(label)
                            label = gui.CreateFontIndirect(font)
                            top = h//2 + round(35 * scale)
                            bar = (w//2-round(86*scale), top, w//2+round(86*scale), top+round(3*scale))
                            gui.SetWindowPos(hwnd, con.HWND_TOPMOST, x, y, right-x, bottom-y,
                                             con.SWP_SHOWWINDOW | con.SWP_NOACTIVATE)
                            gui.UpdateWindow(hwnd)
                            self.shown.set()
                        else:
                            gui.ShowWindow(hwnd, con.SW_HIDE)
                        previous = rect
                    if rect and bar:
                        gui.InvalidateRect(hwnd, bar, False)
                except pywintypes.error:
                    pass  # Windows can briefly remove the output during a modeset.
                self.stopped.wait(.08)
        except Exception:
            traceback.print_exc()
        finally:
            self.shown.set()
            if hwnd:
                gui.DestroyWindow(hwnd)
            if atom:
                gui.UnregisterClass(atom, cls.hInstance)
            if label:
                gui.DeleteObject(label)
            gui.DeleteObject(brush)
            gui.DeleteObject(track)
            gui.DeleteObject(accent)
