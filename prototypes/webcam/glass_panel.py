"""Borderless workspace palette with opaque controls and rounded chrome."""
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageDraw, ImageTk
import pywintypes
import win32con
import win32gui


RESIZE_CURSORS = {"w": "size_we", "e": "size_we", "n": "size_ns", "s": "size_ns",
                  "nw": "size_nw_se", "se": "size_nw_se", "ne": "size_ne_sw", "sw": "size_ne_sw"}


class Glass(tk.Canvas):
    key = "#fe00fd"
    surface = "#192027"
    opacity = 1.0
    escape_hotkey_id = 1

    def __init__(self, window, title, close, on_move):
        super().__init__(window, bg=self.key, highlightthickness=0)
        self.pack(fill="both", expand=True)
        self.window = window
        self.close = close
        self.escape_window = None
        self.escape_pressed = False
        self.escape_poll = None
        self.on_move = on_move
        self.scale = float(self.tk.call("tk", "scaling")) * .75
        self.width = self.px(430)
        self.pad = self.px(12)
        self.origin = None
        self.wrapped = []
        self.material_size = None
        self.size = None
        self.panel_height = None
        self.backdrop_tint = None
        self.pending_show = None
        self.reveal_idle = None
        self.scroll_layout = None
        window.overrideredirect(True)
        window.attributes("-toolwindow", True)
        window.attributes("-topmost", True)
        window.attributes("-transparentcolor", self.key)
        window.attributes("-alpha", self.opacity)

        self.material_item = self.create_image(0, 0, anchor="nw")
        self.title = self.create_text(self.pad * 2, 0, text=title, fill="white", anchor="w",
                                      font=("Segoe UI", 15, "bold"))
        close_button = ttk.Button(self, text="×", width=2, command=close)
        self.close_item = self.create_window(0, 0, window=close_button, anchor="e")
        self.header = max(close_button.winfo_reqheight(), self.px(34)) + self.pad

        self.scroll_area = scroll_area = ttk.Frame(self)
        scroll_area.columnconfigure(1, weight=1)
        scroll_area.rowconfigure(1, weight=1)
        self.viewport = tk.Canvas(scroll_area, bg=ttk.Style(window).lookup("TFrame", "background"),
                                  highlightthickness=0, takefocus=False)
        self.viewport.grid(row=1, column=1, sticky="nsew")
        self.scrollbar = ttk.Scrollbar(scroll_area, orient="vertical", command=self.viewport.yview)
        self.scrollbar.grid(row=1, column=2, sticky="ns")
        self.scrollbar_width = self.scrollbar.winfo_reqwidth()
        scroll_area.columnconfigure(2, minsize=self.scrollbar_width)
        self.viewport.configure(yscrollcommand=self.scrollbar.set)

        self.body = ttk.Frame(self.viewport, padding=self.pad)
        self.body.columnconfigure(0, weight=1)
        self.body_item = self.viewport.create_window(0, 0, window=self.body, anchor="nw")
        self.scroll_item = self.create_window(0, 0, window=scroll_area, anchor="nw")

        self.footer = ttk.Frame(self, padding=self.pad)
        self.footer_item = self.create_window(0, 0, window=self.footer, anchor="nw")
        self.body.bind("<Configure>", self.update_scroll)
        self.body.bind("<Configure>", self.queue_reveal, add="+")
        self.viewport.bind("<Configure>", self.update_scroll)
        self.viewport.bind("<Configure>", self.queue_reveal, add="+")
        self.footer.bind("<Configure>", self.queue_reveal, add="+")
        self.bind("<Map>", self.queue_reveal)
        self.bind("<Destroy>", self.dispose)
        self.bind("<Motion>", self.hover_edge)
        self.bind("<ButtonPress-1>", self.start_move)
        self.bind("<B1-Motion>", self.move)
        self.bind("<ButtonRelease-1>", self.end_move)
        window.bind("<MouseWheel>", self.wheel, add="+")
        window.bind("<FocusIn>", lambda event: self.reveal(event.widget), add="+")
        def dismiss_on_escape(_):
            close()
            return "break"

        window.bind("<Escape>", dismiss_on_escape)

    def set_escape_hotkey(self, enabled):
        if enabled == (self.escape_window is not None):
            return
        if not enabled:
            hwnd = self.escape_window
            self.escape_window = None
            self.escape_pressed = False
            if self.escape_poll is not None:
                self.window.after_cancel(self.escape_poll)
                self.escape_poll = None
            try:
                win32gui.UnregisterHotKey(hwnd, self.escape_hotkey_id)
            finally:
                win32gui.DestroyWindow(hwnd)
            return

        hwnd = None
        try:
            # The message-only window receives Escape even when Tk has lost focus.
            hwnd = win32gui.CreateWindow("Static", "", 0, 0, 0, 0, 0, win32con.HWND_MESSAGE, 0, 0, None)
            previous_proc = win32gui.GetWindowLong(hwnd, win32con.GWL_WNDPROC)

            def window_proc(window, message, wparam, lparam):
                if message == win32con.WM_HOTKEY and wparam == self.escape_hotkey_id:
                    self.escape_pressed = True
                    return 0
                return win32gui.CallWindowProc(previous_proc, window, message, wparam, lparam)

            win32gui.SetWindowLong(hwnd, win32con.GWL_WNDPROC, window_proc)
            win32gui.RegisterHotKey(hwnd, self.escape_hotkey_id, win32con.MOD_NOREPEAT, win32con.VK_ESCAPE)
        except pywintypes.error:
            if hwnd is not None:
                win32gui.DestroyWindow(hwnd)
            return
        self.escape_window = hwnd
        self.escape_poll = self.window.after(30, self.poll_escape)

    def poll_escape(self):
        # Run Tk actions from the Tk timer, outside the native window procedure.
        self.escape_poll = None
        if self.escape_pressed:
            self.escape_pressed = False
            self.close()
        if self.escape_window is not None:
            self.escape_poll = self.window.after(30, self.poll_escape)

    def px(self, value):
        return round(value * self.scale)

    def wrap(self, label):
        self.wrapped.append(label)
        label.configure(wraplength=self.width - self.pad * 4 - self.scrollbar_width)

    def update_scroll(self, _=None):
        height = self.body.winfo_reqheight()
        layout = (self.viewport.winfo_width(), height, height > self.viewport.winfo_height())
        if layout == self.scroll_layout:
            return
        previous = self.scroll_layout
        self.scroll_layout = layout
        if previous is None or layout[:2] != previous[:2]:
            self.viewport.configure(scrollregion=(0, 0, layout[0], height))
        if previous is not None and layout[2] == previous[2]:
            return
        if layout[2]:
            self.scrollbar.grid()
        else:
            self.scrollbar.grid_remove()

    def reveal(self, widget):
        parent = widget
        while parent is not None and parent is not self.body:
            parent = getattr(parent, "master", None)
        if parent is None or not widget.winfo_ismapped():
            return
        height = self.body.winfo_reqheight()
        top = widget.winfo_rooty() - self.body.winfo_rooty()
        bottom = top + widget.winfo_height()
        visible_top = self.viewport.canvasy(0)
        visible_height = self.viewport.winfo_height()
        if top < visible_top or widget.winfo_height() > visible_height:
            self.viewport.yview_moveto(max(0, top - self.pad) / height)
        elif bottom > visible_top + visible_height:
            self.viewport.yview_moveto((bottom + self.pad - visible_height) / height)

    def wheel(self, event):
        if self.scrollbar.winfo_ismapped() and isinstance(event.widget, tk.Misc):
            if event.widget.winfo_class() != "TCombobox":
                self.viewport.yview_scroll(-int(event.delta / 120), "units")

    def fit(self, x, y):
        l, t, r, b = self.output_area
        w, h = self.size
        return max(l, min(x, r-w)), max(t, min(y, b-h))

    def use_panel_size(self):
        from monitor_settings import PATH, load_preference
        dimensions = load_preference(PATH.with_name("panel-size.json"), [])
        if len(dimensions) != 2 or not all(type(value) is int and 0 < value <= 32768 for value in dimensions):
            dimensions = (460, 540)
        self.width = self.px(max(360, dimensions[0]))
        self.panel_height = self.px(max(280, dimensions[1]))
        self.fit_body(self.width - self.pad * 2 - self.scrollbar_width)

    def size_content(self, width):
        _, t, _, b = self.output_area
        footer_height = self.footer.winfo_reqheight()
        navigation_height = max((widget.winfo_reqheight() for widget in self.scroll_area.grid_slaves(row=0)), default=0)
        content_height = self.body.winfo_reqheight() + navigation_height
        chrome = self.header + footer_height + self.pad
        desired = self.panel_height if self.panel_height else content_height + chrome
        body_height = max(1, min(desired, b - t) - chrome)
        self.itemconfigure(self.scroll_item, width=width, height=body_height)
        self.coords(self.footer_item, self.pad, self.header + body_height)
        self.itemconfigure(self.footer_item, width=width, height=footer_height)
        return self.header + body_height + footer_height + self.pad

    def resize_to_content(self):
        if self.pending_show is not None or not self.window.winfo_viewable() or self.size is None:
            return
        self.update_idletasks()
        width, height = self.size
        new_height = self.size_content(width - self.pad * 2)
        if new_height != height:
            x, y, _, _ = win32gui.GetWindowRect(self._window_handle())
            self.size = width, new_height
            self.update_material()
            self.position_window(x, y, False)
        self.update_scroll()

    def update_material(self):
        if self.material_size == self.size:
            return
        w, h = self.size
        from monitor_settings import workspace_theme
        from workspace_styles import high_contrast_colors
        colors = high_contrast_colors()
        solid = workspace_theme() == "Solid Dark"
        surface, outline = (colors["window"], colors["text"]) if colors else (self.surface, "#98a2a8")
        self.itemconfigure(self.title, fill=colors["text"] if colors else "#edf2ef")
        material = Image.new("RGB", self.size, self.key)
        draw = ImageDraw.Draw(material)
        if colors:
            draw.rectangle((0, 0, w-1, h-1), fill=surface, outline=outline)
        else:
            draw.rounded_rectangle((0, 0, w-1, h-1), radius=self.px(19),
                                   fill=surface if solid else self.backdrop_tint or "#2d3942", outline=outline)
            if not solid:
                draw.line((self.pad * 2, self.header - 1, w - self.pad * 2, self.header - 1), fill="#637680")
        self.material = ImageTk.PhotoImage(material, master=self)
        self.itemconfigure(self.material_item, image=self.material)
        self.material_size = self.size

    def refresh_material(self):
        if self.size is not None:
            self.material_size = None
            self.update_material()

    def position_window(self, x, y, centered):
        w, h = self.size
        if centered:
            x, y = x - w // 2, y - h // 2
        x, y = self.fit(x, y)
        win32gui.SetWindowPos(self._window_handle(), win32con.HWND_TOPMOST, x, y, w, h, win32con.SWP_SHOWWINDOW)

    def queue_reveal(self, _=None):
        if self.pending_show is not None and self.reveal_idle is None:
            self.reveal_idle = self.window.after_idle(self.finish_show)

    def cancel_reveal(self, _):
        if self.reveal_idle is not None:
            self.window.after_cancel(self.reveal_idle)
            self.reveal_idle = None

    def dispose(self, event):
        if event.widget is self:
            self.pending_show = None
            self.cancel_reveal(event)
            self.set_escape_hotkey(False)

    def finish_show(self):
        self.update_idletasks()
        self.reveal_idle = None
        if self.pending_show is None or not self.window.winfo_viewable() or not self.winfo_ismapped():
            return
        x, y, centered = self.pending_show
        w, h = self.size
        if (self.scroll_area.winfo_width() != w - self.pad * 2
                or self.scroll_area.winfo_height() != int(self.itemcget(self.scroll_item, "height"))
                or self.footer.winfo_width() != w - self.pad * 2
                or self.footer.winfo_height() != int(self.itemcget(self.footer_item, "height"))):
            return
        self.fit_body(self.viewport.winfo_width())
        self.update_idletasks()
        # Narrow rows may have wrapped during the first layout at the final width.
        height = self.size_content(w - self.pad * 2)
        if height != h:
            self.size = w, height
            self.position_window(x, y, centered)
            self.queue_reveal()
            return
        self.pending_show = None
        self.update_material()
        self.update_scroll()
        self.update_idletasks()
        self.window.attributes("-alpha", self.opacity)

    def fit_body(self, width):
        self.viewport.itemconfigure(self.body_item, width=width)
        for label in self.wrapped:
            label.configure(wraplength=max(1, width - self.pad * 2))

    def show(self, x, y, output_area, owner, *, centered=False):
        self.pending_show = None
        self.output_area = output_area
        self.origin = None
        self.update_idletasks()
        l, _, r, _ = output_area
        preferred = self.width if self.panel_height else max(
            self.width, self.body.winfo_reqwidth() + self.pad * 2 + self.scrollbar_width)
        w = min(r-l, max(preferred, self.footer.winfo_reqwidth() + self.pad * 2))
        content_width = w - self.pad * 2
        body_width = max(1, content_width - self.scrollbar_width)
        self.fit_body(body_width)
        self.update_idletasks()
        self.coords(self.title, self.pad * 2, self.header // 2)
        self.coords(self.close_item, w - self.pad, self.header // 2)
        self.coords(self.scroll_item, self.pad, self.header)

        # Tk places canvas children and reflows rows when the window first maps.
        h = self.size_content(content_width)
        self.size = w, h
        from monitor_settings import workspace_theme
        from workspace_styles import high_contrast_colors
        if workspace_theme() != "Solid Dark" and not high_contrast_colors():
            from PIL import ImageGrab
            sx, sy = self.fit(x - w // 2 if centered else x, y - h // 2 if centered else y)
            try:
                sample = ImageGrab.grab(bbox=(sx, sy, sx + w, sy + self.header), all_screens=True)
                rgb = sample.resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
                tint = tuple(base + value // 10 for base, value in zip((32, 42, 48), rgb))
                if tint != self.backdrop_tint:
                    self.backdrop_tint = tint
                    self.material_size = None
            except OSError:
                pass
        self.window.geometry(f"{w}x{h}")
        self.window.attributes("-alpha", 0)
        try:
            self.window.deiconify()
            self.window.update_idletasks()
            hwnd = self._window_handle()
            win32gui.SetWindowLong(hwnd, win32con.GWL_HWNDPARENT, owner)
            self.position_window(x, y, centered)
        except Exception:
            self.window.withdraw()
            self.window.attributes("-alpha", self.opacity)
            raise
        try:
            win32gui.SetForegroundWindow(hwnd)
        except pywintypes.error:
            # Windows can deny activation if another app receives input while the panel opens.
            pass
        self.window.focus_force()
        self.pending_show = x, y, centered
        self.queue_reveal()

    def prompt(self, title, message, *, confirm=None):
        owner = self._window_handle()
        left, top, right, bottom = win32gui.GetWindowRect(owner)
        return show_prompt(self.window, title, message, self.output_area, owner,
                           center=((left + right) // 2, (top + bottom) // 2), confirm=confirm)

    def _window_handle(self):
        return win32gui.GetAncestor(self.window.winfo_id(), win32con.GA_ROOT)

    def resize_edge(self, event):
        if self.panel_height is None or not self.size:
            return ""
        width, height = self.size
        border, corner = self.px(7), self.px(21)
        horizontal = "w" if event.x < corner else "e" if event.x >= width - corner else ""
        vertical = "n" if event.y < corner else "s" if event.y >= height - corner else ""
        if horizontal and vertical:
            return vertical + horizontal
        if min(event.x, width - 1 - event.x, event.y, height - 1 - event.y) < border:
            return vertical + horizontal
        return ""

    def hover_edge(self, event):
        cursor = RESIZE_CURSORS.get(self.resize_edge(event), "")
        if self.cget("cursor") != cursor:
            self.configure(cursor=cursor)

    def start_move(self, event):
        edge = self.resize_edge(event)
        if edge or (0 <= event.x < self.bbox(self.close_item)[0] and 0 <= event.y < self.header):
            self.origin = win32gui.GetWindowRect(self._window_handle()), event.x_root, event.y_root, edge

    def move(self, event):
        if self.origin is None:
            return
        rect, start_x, start_y, edge = self.origin
        left, top, right, bottom = rect
        dx, dy = event.x_root - start_x, event.y_root - start_y
        if not edge:
            left, top = self.fit(left + dx, top + dy)
            win32gui.SetWindowPos(self._window_handle(), 0, left, top, 0, 0,
                win32con.SWP_NOSIZE | win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)
            return
        west, north, east, south = self.output_area
        minimum_width = min(right - left, max(self.px(360), self.footer.winfo_reqwidth() + self.pad * 2))
        minimum_height = min(bottom - top, self.px(280))
        if "w" in edge:
            left = max(west, min(left + dx, right - minimum_width))
        if "e" in edge:
            right = min(east, max(right + dx, left + minimum_width))
        if "n" in edge:
            top = max(north, min(top + dy, bottom - minimum_height))
        if "s" in edge:
            bottom = min(south, max(bottom + dy, top + minimum_height))
        if self.size == (right - left, bottom - top):
            return
        self.width, self.panel_height = right - left, bottom - top
        self.size = self.width, self.panel_height
        self.coords(self.close_item, self.width - self.pad, self.header // 2)
        content_width = self.width - self.pad * 2
        self.fit_body(content_width - self.scrollbar_width)
        self.size_content(content_width)
        self.update_material()
        self.position_window(left, top, False)

    def end_move(self, event):
        if self.origin is None:
            return
        rect, _, _, edge = self.origin
        self.move(event)
        self.origin = None
        position = win32gui.GetWindowRect(self._window_handle())[:2]
        if position != rect[:2]:
            self.on_move(*position)
        if edge and self.size != (rect[2] - rect[0], rect[3] - rect[1]):
            from monitor_settings import PATH, save
            try:
                save([round(value / self.scale) for value in self.size], destination=PATH.with_name("panel-size.json"))
            except OSError as error:
                self.prompt("Panel size", str(error))


def show_prompt(parent, title, message, area, owner=0, *, center=None, confirm=None, cancel="Cancel", content=None):
    previous_focus = parent.focus_get()
    window = tk.Toplevel(parent)
    window.withdraw()
    accepted = False

    def accept():
        nonlocal accepted
        accepted = True
        window.destroy()

    try:
        window.title(title)
        window.protocol("WM_DELETE_WINDOW", window.destroy)
        dialog = Glass(window, title, window.destroy, lambda *_: None)
        label = ttk.Label(dialog.body, text=message, justify="left")
        dialog.wrap(label)
        label.grid(sticky="ew")
        if content:
            content(dialog)

        dialog.footer.columnconfigure(0, weight=1)
        dismiss = ttk.Button(dialog.footer, text=cancel if confirm else "OK", command=window.destroy,
                             style="TButton" if confirm else "Apply.TButton")
        dismiss.grid(row=0, column=1, sticky="e")
        dismiss.bind("<Return>", lambda _: dismiss.invoke())
        if confirm:
            primary = ttk.Button(dialog.footer, text=confirm, command=accept, style="Apply.TButton")
            primary.grid(row=0, column=2, sticky="e", padx=(dialog.px(6), 0))
            primary.bind("<Return>", lambda _: primary.invoke())

        if center is None:
            left, top, right, bottom = area
            center = (left + right) // 2, (top + bottom) // 2
        dialog.show(*center, area, owner, centered=True)
        dismiss.focus_set()
        window.grab_set()
        parent.wait_window(window)
    finally:
        if window.winfo_exists():
            window.destroy()
        if previous_focus is not None and previous_focus.winfo_viewable():
            previous_focus.focus_force()
    return accepted
