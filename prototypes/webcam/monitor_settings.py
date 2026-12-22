"""Per-monitor settings for the tracked desktop workspace."""
import json
from math import gcd, hypot, isfinite
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import time
import tkinter as tk
from tkinter import ttk

from workspace_styles import ACCENT, BG, EDGE, MUTED, PANEL, TEXT, remove_button_style, theme

ROLES = ("Center", "Left", "Right")
EXTRA_ROLES = tuple(f"Monitor {number}" for number in range(4, 10))
ALL_ROLES = ROLES + EXTRA_ROLES
ORIENTATIONS = ("Landscape", "Portrait", "Landscape (flipped)", "Portrait (flipped)")
PATH = Path(os.environ["LOCALAPPDATA"]) / "VRM" / "monitors.json"
RATIOS = ("Match desktop", "16:9", "16:10", "4:3", "21:9", "29:9", "32:9", "9:16", "1:1")
# These display modes are marketed under a nominal aspect ratio.
NOMINAL_RESOLUTION_RATIOS = {
    (1360, 768): "16:9", (1366, 768): "16:9",
    (2560, 1080): "21:9", (3440, 1440): "21:9", (3840, 1600): "21:9", (5120, 2160): "21:9",
}
MIN_SCALE, MAX_SCALE = 10, 300
MAX_CURVATURE = 90
# Labels, units and limits shared by the inspector and saved-profile validation.
PLACEMENT_FIELDS = {
    "scale": ("Size", "%", MIN_SCALE, MAX_SCALE),
    "x": ("Horizontal offset", "%", -100, 100),
    "y": ("Vertical offset", "%", -100, 100),
    "depth": ("Depth offset", "cm", -60, 40),
    "curvature": ("Curvature", "\N{DEGREE SIGN}", 0, MAX_CURVATURE),
    "yaw": ("Turn", "\N{DEGREE SIGN}", -80, 80),
    "pitch": ("Tilt", "\N{DEGREE SIGN}", -80, 80),
    "roll": ("Roll", "\N{DEGREE SIGN}", -180, 180),
}


class FieldError(ValueError):
    def __init__(self, key, message):
        super().__init__(message)
        self.key = key


def placement_value(key, value, *, from_text=False):
    label, unit, low, high = PLACEMENT_FIELDS[key]
    if from_text:
        raw = value.strip().removesuffix(unit).strip().replace(",", ".")
        try:
            value = float(raw)
        except ValueError:
            value = None
    if type(value) not in (int, float) or not low <= value <= high:
        raise FieldError(key, f"{label} must be a number from {low} to {high}{unit}.")
    return value


# World-space pivot and long edge, in meters.
PLACEMENT = {"Center": (0, 0, -.16, .365), "Left": (-.305, -.003, -.245, .218),
             "Right": (.305, -.003, -.245, .218)}


def aspects(p):
    desktop = p["height"]/p["width"] if p["orientation"] % 2 else p["width"]/p["height"]
    if p.get("ratio", RATIOS[0]) == RATIOS[0]:
        return desktop, desktop
    w,h = map(int, p["ratio"].split(":"))
    return desktop, w/h


def desktop_orientation(p):
    return 0 if p["width"] == p["height"] else p["orientation"]


def resolution_ratio(width, height):
    divisor = gcd(width, height)
    return NOMINAL_RESOLUTION_RATIOS.get((width, height), f"{width // divisor}:{height // divisor}")


def defaults(roles=ROLES):
    return {role: dict(width=1920, height=1080, orientation=0, refresh_hz=None, scale=100, x=0, y=0,
                       yaw=0, pitch=0, roll=0, orbit_horizontal=True, orbit_vertical=True,
                       desktop_x=None, desktop_y=None, ratio=RATIOS[0], curvature=0, depth=0)
            for role in roles}


def hinged_side(panes, role):
    return (role in ("Left", "Right") and panes.get("Center", {}).get("hinged_sides", False)
            and not panes[role].get("detached", False))


def duplicate_pane(panes, source, destination, screen_width, eye):
    import numpy as np
    from preview import VIEW_WIDTH, VIEW_HEIGHT, project, workspace_world

    pane = dict(panes[source])
    # Output slots have different physical dimensions and depths at 100% scale.
    pane["frame_basis"] = pane.get("frame_basis", source)
    for key in ("hinged_sides", "static_eye", "manual_eye", "detached"):
        pane.pop(key, None)
    if destination in ("Left", "Right") and panes["Center"].get("hinged_sides"):
        pane["detached"] = True
    pane.update(enabled=True, desktop_x=None, desktop_y=None)
    def center(points):
        q = project(points, screen_width)
        return (q.min(axis=0) + q.max(axis=0)) / (2 * np.array([VIEW_WIDTH, VIEW_HEIGHT]))

    original = center(workspace_world(panes, screen_width, eye)[source])
    target = original + np.where(original < .5, .04, -.04)
    for _ in range(8):
        delta = target - center(workspace_world({destination: pane}, screen_width, eye)[destination])
        if np.max(np.abs(delta)) < .0005:
            break
        pane["x"], pane["y"] = map(float, np.clip(
            np.array([pane["x"], pane["y"]]) + 100 * delta, -100, 100))
    return pane


def validate(p):
    if p.get("frame_basis", "Center") not in ALL_ROLES or type(p.get("detached", False)) is not bool:
        raise ValueError("Invalid monitor frame placement.")
    for key in ("frame_diagonal", "frame_aspect_factor", "diagonal_inches"):
        if key in p and (type(p[key]) not in (int, float) or not isfinite(p[key]) or p[key] <= 0):
            raise ValueError("Invalid monitor frame dimensions.")
    if p.get("ratio", RATIOS[0]) not in RATIOS:
        raise ValueError("Choose a supported frame ratio.")
    if any(type(p[k]) is not int or p[k] <= 0 for k in ("width", "height")):
        raise ValueError("Choose a positive desktop resolution.")
    if p.get("refresh_hz") is not None and (type(p["refresh_hz"]) is not int or p["refresh_hz"] <= 1):
        raise ValueError("Choose Automatic or a supported refresh rate.")
    if type(p["orientation"]) is not int or p["orientation"] not in range(len(ORIENTATIONS)):
        raise ValueError("Choose a display orientation.")
    if any(type(p.get(key, True)) is not bool for key in ("orbit_horizontal", "orbit_vertical")):
        raise ValueError("Choose whether to enable each orbit axis.")
    eye = p.get("static_eye")
    if eye is not None and (not isinstance(eye, list) or len(eye) != 3 or
                            any(type(v) not in (float, int) or not isfinite(v) for v in eye) or eye[2] <= 0):
        raise ValueError("Invalid saved viewer position.")
    if type(p.get("manual_eye", False)) is not bool or (p.get("manual_eye") and eye is None):
        raise ValueError("Invalid manual viewer position.")
    if type(p.get("enabled", True)) is not bool or any(
            p.get(key) is not None and type(p[key]) is not int for key in ("desktop_x", "desktop_y")):
        raise ValueError("Invalid desktop placement.")
    for key in PLACEMENT_FIELDS:
        placement_value(key, p.get(key, 0) if key in ("curvature", "depth") else p[key])


def load(source=None):
    source = source or PATH
    result = defaults()
    if source.exists():
        data = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or any(not isinstance(value, dict) for value in data.values()):
            raise ValueError("Invalid monitor profile")
        for role in (*ROLES, *(role for role in EXTRA_ROLES if role in data)):
            if role not in result:
                result.update(defaults((role,)))
            result[role].update(data.get(role, {}))
            # Older profiles wrote a top offset of zero for every automatic side.
            if "auto_alignment_version" not in result[role] and result[role]["desktop_x"] is None and result[role]["desktop_y"] == 0:
                result[role]["desktop_y"] = None
            result[role]["auto_alignment_version"] = 1
            validate(result[role])
    return result


def save(settings, *, destination=None):
    destination = destination or PATH
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = NamedTemporaryFile(dir=destination.parent, delete=False, mode="w", encoding="utf-8")
    path = Path(temp.name)
    try:
        with temp:
            json.dump(settings, temp)
        # Windows rejects replacement while another reader holds a non-delete-sharing handle.
        for attempt in range(5):
            try:
                os.replace(path, destination)
                break
            except PermissionError as error:
                if getattr(error, "winerror", None) not in (5, 32, 33) or attempt == 4:
                    raise
                time.sleep(.02 * (attempt + 1))
    finally:
        path.unlink(missing_ok=True)


def load_preference(path, default):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return value if type(value) is type(default) else default


def layout_snapshot(settings, roles):
    snapshot = defaults(role for role in ALL_ROLES if role in roles)
    for role, pane in snapshot.items():
        for key in pane:
            pane[key] = settings[role].get(key, pane[key])
        for key in ("frame_basis", "detached", "frame_diagonal", "frame_aspect_factor", "diagonal_inches"):
            if key in settings[role]:
                pane[key] = settings[role][key]
    if settings["Center"].get("hinged_sides"):
        snapshot["Center"]["hinged_sides"] = True
    if settings["Center"].get("static_eye") is not None:
        snapshot["Center"]["static_eye"] = list(settings["Center"]["static_eye"])
        if settings["Center"].get("manual_eye"):
            snapshot["Center"]["manual_eye"] = True
    return snapshot


def load_layouts(path):
    try:
        layouts = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    try:
        if not isinstance(layouts, list):
            raise ValueError
        result = []
        for index, entry in enumerate(layouts):
            named = isinstance(entry, dict) and "panes" in entry
            layout = entry["panes"] if named else entry
            name = entry.get("name") if named else f"Layout {index + 1}"
            if not isinstance(name, str) or not name.strip():
                raise ValueError
            if (not isinstance(layout, dict) or "Center" not in layout
                    or layout.keys() - set(ALL_ROLES)):
                raise ValueError
            for pane in layout.values():
                if not isinstance(pane, dict):
                    raise ValueError
                validate(pane)
            result.append({"name": name, "panes": layout_snapshot(layout, layout)})
        return result
    except (ValueError, KeyError, TypeError):
        raise ValueError("The saved layouts file could not be read.") from None


def restore_layout(settings, layout):
    # Persist disabled defaults too, since loading monitors.json fills in missing side roles.
    candidate = {**defaults(), **settings, **layout}
    return {role: {**pane, "enabled": role in layout, "auto_alignment_version": 1}
            for role, pane in candidate.items()}


def layout_thumbnail(master, layout, screen_width, width, height):
    from PIL import Image, ImageDraw, ImageTk
    from preview import NEUTRAL, VIEW_HEIGHT, VIEW_WIDTH, project, workspace_world

    # Show the neutral projection using a fixed output frame so offsets and relative sizes read clearly.
    extent = 3
    image = Image.new("RGB", (width * extent, height * extent), BG)
    draw = ImageDraw.Draw(image)
    world = workspace_world(layout, screen_width, NEUTRAL)
    scale = ((image.width - 4) / VIEW_WIDTH, (image.height - 4) / VIEW_HEIGHT)
    for role in sorted(world, key=lambda role: world[role][:, 2].mean()):
        points = [tuple(point) for point in project(world[role], screen_width) * scale + 2]
        fill, outline = (("#46796c", ACCENT) if role == "Center" else ("#445a63", "#b6c3c3"))
        draw.polygon(points, fill=fill, outline=outline, width=extent)
    return ImageTk.PhotoImage(image.resize((width, height), Image.Resampling.BOX), master=master)


def workspace_theme():
    return load_preference(PATH.with_name("workspace-theme.json"), "Dark Glass")


class DisplayMap(tk.Canvas):
    def __init__(self, parent, panel, select, colors=None):
        self.px = panel.px
        self.choose = select
        self.boxes = {}
        self.active = None
        self.colors = colors or {"window": BG, "control": EDGE, "text": TEXT,
                                 "selected": ACCENT, "selected_text": BG}
        super().__init__(parent, height=self.px(154), width=1, highlightthickness=0,
                         background=self.colors["window"], cursor="hand2")
        self.bind("<Configure>", self.paint)
        self.bind("<Button-1>", self.pick)

    def show(self, boxes, active):
        self.boxes, self.active = boxes, active
        self.paint()

    def paint(self, event=None):
        self.delete("all")
        self.targets = {}
        width, height = self.winfo_width(), self.winfo_height()
        if width < 10 or not self.boxes:
            return
        for role in sorted(self.boxes, key=lambda name: name == self.active):
            left, top, right, bottom = self.boxes[role]
            center_x = (left + right) * width / 2
            center_y = (top + bottom) * height / 2
            half_width = max(self.px(11), (right - left) * width / 2 - 2)
            half_height = max(self.px(11), (bottom - top) * height / 2 - 2)
            center_x = max(half_width, min(width - half_width, center_x))
            center_y = max(half_height, min(height - half_height, center_y))
            selected = role == self.active
            ink = self.colors["selected_text" if selected else "text"]
            left, right = center_x - half_width, center_x + half_width
            top, bottom = center_y - half_height, center_y + half_height
            radius = self.px(6)
            tile = self.create_polygon(left + radius, top, right - radius, top, right, top,
                                       right, top + radius, right, bottom - radius, right, bottom,
                                       right - radius, bottom, left + radius, bottom, left, bottom,
                                       left, bottom - radius, left, top + radius, left, top,
                                       smooth=True, fill=self.colors["selected" if selected else "control"],
                                       outline=ink if "button_text" in self.colors else "")
            label = self.create_text(center_x, center_y, text=str(ALL_ROLES.index(role) + 1),
                                     font=("Segoe UI", 11, "bold"), fill=ink)
            self.targets[tile] = self.targets[label] = role

    def pick(self, event):
        hits = self.find_overlapping(event.x, event.y, event.x, event.y)
        if hits:
            self.choose(self.targets[hits[-1]], event)


class LayoutEditor:
    def __init__(self, dialog, settings, modes, apply, screen_width, bridge, on_move,
                 add_monitor=None, remove_monitor=None, window_zones=False, *,
                 initial_role="Center", initial_tab=None, source_actions=(), source_status=None, virtual_home=None,
                 duplicate_monitor=None, physical_display=None):
        import numpy as np
        self.bridge = bridge
        self.eye = np.asarray(settings["Center"].get("static_eye") or bridge.eye())
        self.win, self.modes, self.apply = dialog, modes, apply
        self.data = {role: dict(p) for role,p in settings.items()}
        self.screen_width = screen_width
        from physical_display import PhysicalDisplay
        self.detected_display = physical_display or PhysicalDisplay(
            "", "Output", screen_width*1000, screen_width*1000*9/16, "estimated")
        self.calibration_path = PATH.with_name("screen-calibration.json")
        self.display = self.detected_display.with_saved_calibration(load_preference(self.calibration_path, {}))
        from preview import sync_frame_sizes
        sync_frame_sizes(self.data, screen_width, self.display)
        self.base = {role: dict(pane) for role, pane in self.data.items()}
        self.last_diagonal = None
        self.role = initial_role if initial_role in modes else "Center"
        self.drag = None
        self.drag_timer = None
        self.last_point = None
        self.guides = []
        self.outline_points = {}
        self.projected_frames = {}
        self.last_offsets = {}
        self.outline_size = None
        self.fields = {}
        self.virtual_home = virtual_home
        self.refresh_label = None
        snap_path = PATH.with_name("layout-snap.json")
        self.snap = tk.BooleanVar(dialog, load_preference(snap_path, True))
        self.selected = tk.StringVar(dialog, self.role)
        self.identify_timer = None
        colors = theme(dialog)
        self.high_contrast = bool(colors)
        self.outline_color = colors["text"] if colors else "#b6c3c3"
        self.selection_color = colors["selected"] if colors else ACCENT
        self.canvas = tk.Canvas(dialog, bg="#fe00fd", highlightthickness=0)
        self.canvas.place(x=0, y=0, relwidth=1, relheight=1)
        from glass_panel import Glass
        self.inspector = tk.Toplevel(dialog)
        # Tk can recreate a transient window's native wrapper after it maps,
        # losing the position and z-order set by Glass.show.
        self.inspector.withdraw()
        self.inspector.title("VRM layout controls")
        glass = self.glass = Glass(self.inspector, "Edit zone layout" if window_zones else "Edit monitor layout", dialog.destroy, on_move)
        glass.use_panel_size()
        gap = glass.px(6)
        self.map = DisplayMap(glass.body, glass, self.start_map_drag, colors)
        self.map.configure(height=glass.px(96))
        self.map.grid(sticky="ew", pady=(0, gap))
        self.map.bind("<B1-Motion>", self.move_on_map)
        self.map.bind("<ButtonRelease-1>", lambda _: self.finish_drag())
        picker = ttk.Frame(glass.body)
        picker.grid(sticky="ew", pady=(0, gap * 2))
        picker.columnconfigure(1, weight=1)
        ttk.Label(picker, text="Zone" if window_zones else "Monitor", style="Section.TLabel").grid(row=0, column=0, sticky="w", padx=(0, gap))
        roles = ttk.Combobox(picker, width=10, font=("Segoe UI", 10), textvariable=self.selected, values=list(modes), state="readonly")
        roles.grid(row=0, column=1, sticky="ew")
        roles.bind("<<ComboboxSelected>>", lambda _: self.select(self.selected.get()))
        ttk.Button(picker, text="Identify", command=self.identify).grid(row=0, column=2, padx=(gap, 0))
        picker_actions = ttk.Frame(picker)
        picker_actions.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(gap, 0))
        picker_actions.columnconfigure((0, 1), weight=1, uniform="actions")
        if add_monitor:
            ttk.Button(picker_actions, text="Add zone" if window_zones else "Add monitor", style="Add.TButton",
                       command=lambda: add_monitor(glass)).grid(
                           row=0, column=0, sticky="ew", padx=(0, gap if remove_monitor else 0))
        self.close_buttons = {}
        self.remove_selected = None
        if remove_monitor:
            self.remove_selected = ttk.Button(
                picker_actions, text="Remove zone" if window_zones else "Remove monitor", style="Remove.TButton",
                command=lambda: remove_monitor(glass, self.role))
            self.remove_selected.grid(row=0, column=int(bool(add_monitor)), sticky="ew")
            self.close_inset = glass.px(12)
            self.close_size = glass.px(26)
            close_style = remove_button_style(self.canvas, self.close_size, colors)
            for role in modes:
                if role == "Center":
                    continue
                button = ttk.Button(self.canvas, text=f"Remove {role}", style=close_style,
                                    command=lambda role=role: remove_monitor(glass, role))
                button.bind("<Return>", lambda event: event.widget.invoke())
                self.close_buttons[role] = self.canvas.create_window(
                    0, 0, window=button, anchor="ne", width=self.close_size, height=self.close_size)
        second_row = int(bool(add_monitor or remove_monitor))
        action_padding = (gap if second_row else 0, 0)
        ttk.Button(picker_actions, text="Smart Align", command=self.smart_align,
                   state="normal" if len(modes) > 1 else "disabled").grid(
                       row=second_row, column=0, sticky="ew", padx=(0, gap), pady=action_padding)
        if duplicate_monitor:
            ttk.Button(picker_actions, text="Duplicate zone" if window_zones else "Duplicate monitor",
                       command=lambda: self.duplicate(duplicate_monitor)).grid(
                           row=second_row, column=1, sticky="ew", pady=action_padding)
        style = ttk.Style(dialog)
        from monitor_gizmo import MonitorGizmo
        self.gizmo = MonitorGizmo(self.canvas, glass.px)
        style.configure("LayoutGroup.TLabel", font=("Segoe UI", 10, "bold"), foreground=ACCENT)
        style.configure("Layout.TSpinbox", fieldbackground=PANEL, background=EDGE, foreground=TEXT,
                        arrowcolor=TEXT, insertcolor=TEXT, padding=(gap // 2, gap // 3))
        style.map("Layout.TSpinbox", bordercolor=[("invalid", "#ffd1cc"), ("focus", ACCENT)])
        style.configure("Layout.TEntry", padding=(gap, gap * 3 // 4))
        style.map("Layout.TEntry", foreground=[("disabled", MUTED)],
                  bordercolor=[("invalid", "#ffd1cc"), ("focus", ACCENT)])
        if colors:
            style.configure("LayoutGroup.TLabel", foreground=colors["text"])
            style.configure("Layout.TSpinbox", fieldbackground=colors["window"], background=colors["control"],
                            foreground=colors["text"], arrowcolor=colors["button_text"], insertcolor=colors["text"])
            for field_style in ("Layout.TSpinbox", "Layout.TEntry"):
                style.map(field_style, foreground=[("disabled", colors["disabled"])],
                          bordercolor=[("invalid", colors["text"]), ("focus", colors["selected"])])
        self.sections = {}
        self.headers = {}
        self.field_sections = {}
        self.expanded = set()
        precision = "Precise placement"
        self.headers[precision] = ttk.Button(glass.body, command=lambda: self.toggle_section(precision))
        self.headers[precision].grid(sticky="ew", pady=(0, gap))
        transforms = self.sections[precision] = ttk.Frame(glass.body)
        transforms.grid(sticky="ew")
        for column in range(3):
            transforms.columnconfigure(column, weight=1, uniform="transform")
        for index, (key, label) in enumerate((("x", "Horizontal"), ("y", "Vertical"), ("depth", "Depth"),
                                               ("yaw", "Turn"), ("pitch", "Tilt"), ("roll", "Roll"))):
            row, column = divmod(index, 3)
            padding = (gap if column else 0, 0)
            ttk.Label(transforms, text=f"{label} ({PLACEMENT_FIELDS[key][1]})").grid(
                row=row * 2, column=column, sticky="w", padx=padding, pady=(gap, 2))
            variable = tk.StringVar(transforms)
            field = ttk.Entry(transforms, textvariable=variable, width=7, style="Layout.TEntry", font=("Segoe UI", 10))
            field.grid(row=row * 2 + 1, column=column, sticky="ew", padx=padding)
            field.bind("<Return>", self.field_change)
            field.bind("<FocusOut>", self.field_change)
            self.fields[key] = variable, field
            self.field_sections[key] = precision
        self.placement_hint = ttk.Label(transforms, style="Status.TLabel")
        glass.wrap(self.placement_hint)
        self.placement_hint.grid(columnspan=3, sticky="ew", pady=(gap, 0))

        def toggle_snap():
            enabled = self.snap.get()
            try:
                save(enabled, destination=snap_path)
            except OSError as error:
                self.snap.set(not enabled)
                self.show_error(error)
                return
            self.finish_drag()

        ttk.Checkbutton(glass.body, text="Snap to grid and monitors", variable=self.snap,
                        command=toggle_snap, style="Switch.TCheckbutton").grid(sticky="w", pady=gap)
        transforms.grid_remove()
        groups = {
            "Size & shape": [("diagonal_inches", "Screen diagonal"), ("ratio", "Frame ratio"), ("curvature", "Curvature")],
            "Display mode": [("resolution_ratio", "Aspect ratio"), ("resolution", "Resolution"),
                             ("refresh_hz", "Refresh rate"), ("orientation", "Orientation")],
            "Follow head movement": [("orbit_horizontal", "Horizontal"), ("orbit_vertical", "Vertical")],
        }
        if window_zones:
            if not virtual_home:
                groups["Display mode"] = [("resolution", "Frame dimensions"), ("orientation", "Orientation")]
        else:
            groups["Windows desktop position"] = [("desktop_x", "Desktop X"), ("desktop_y", "Desktop Y")]
        self.source_controls = []
        self.source_status = source_status
        header_row = glass.body.grid_size()[1]
        for title, rows in groups.items():
            button = ttk.Button(glass.body, style="Nav.TButton", command=lambda name=title: self.toggle_section(name))
            button.grid(row=header_row, sticky="ew", pady=(gap // 2, 0))
            self.headers[title] = button
            page = ttk.Frame(glass.body, padding=(gap, gap // 2, gap, gap))
            page.columnconfigure(1, weight=1)
            page.grid(row=header_row + 1, sticky="ew")
            header_row += 2
            self.sections[title] = page
            page.grid_remove()
            row = 0
            hints = []

            def add_hint(message=""):
                nonlocal row
                label = ttk.Label(page, text=message, style="Status.TLabel", wraplength=glass.px(305))
                label.grid(row=row, column=0, columnspan=3, sticky="ew", pady=(gap, 0))
                hints.append(label)
                row += 1
                return label

            for key, label in rows:
                if key in ("orbit_horizontal", "orbit_vertical"):
                    var = tk.BooleanVar(page)
                    field = ttk.Checkbutton(page, text=label, variable=var, command=self.field_change,
                                            style="Switch.TCheckbutton")
                    field.grid(row=row, column=0, columnspan=3, sticky="w", pady=gap // 4)
                else:
                    field_label = ttk.Label(page, text=label)
                    field_label.grid(row=row, column=0, sticky="w", padx=(0, gap))
                    if key == "orientation":
                        self.orientation_label = field_label
                    elif key == "refresh_hz":
                        self.refresh_label = field_label
                    elif key == "resolution_ratio":
                        self.resolution_ratio_label = field_label
                    elif key == "resolution":
                        self.resolution_label = field_label
                    var = tk.StringVar(page)
                    choice = key in ("resolution_ratio", "resolution", "refresh_hz", "ratio", "orientation")
                    if key == "diagonal_inches":
                        field = ttk.Combobox(page, textvariable=var, width=8, state="readonly")
                        field.bind("<<ComboboxSelected>>", self.field_change)
                        ttk.Label(page, text="in", style="Status.TLabel").grid(row=row, column=2, sticky="w",
                                                                            padx=(gap // 2, 0))
                    elif choice:
                        field = ttk.Combobox(page, textvariable=var, state="readonly", width=13, font=("Segoe UI", 10))
                        field.bind("<<ComboboxSelected>>", self.field_change)
                    else:
                        if key == "curvature":
                            field = ttk.Spinbox(page, textvariable=var, from_=0, to=MAX_CURVATURE,
                                                increment=5, width=8, command=self.field_change,
                                                font=("Segoe UI", 10), style="Layout.TSpinbox")
                        else:
                            field = ttk.Entry(page, textvariable=var, width=8, style="Layout.TEntry",
                                              font=("Segoe UI", 10))
                        field.bind("<Return>", self.field_change)
                        field.bind("<FocusOut>", self.field_change)
                        unit = "px" if key.startswith("desktop_") else PLACEMENT_FIELDS[key][1]
                        ttk.Label(page, text=unit, style="Status.TLabel").grid(
                            row=row, column=2, sticky="w", padx=(gap // 2, 0))
                    field.grid(row=row, column=1, columnspan=2 if choice else 1, sticky="ew", pady=gap // 4)
                self.fields[key] = var, field
                self.field_sections[key] = title
                row += 1
            if title == "Size & shape":
                self.display_hint = add_hint()
                ttk.Button(page, text="Calibrate physical screen…", command=self.calibrate_display).grid(
                    row=row, column=0, columnspan=3, sticky="w")
                row += 1
                ttk.Button(page, text="Fit available space", command=self.best_size).grid(
                    row=row, column=0, columnspan=3, sticky="w", pady=(gap // 2, 0))
                row += 1
                add_hint("Match desktop uses the source aspect ratio. Curvature bends the frame in degrees. Fit available space resizes it to fit where it is.")
            elif title == "Display mode" and not window_zones:
                add_hint("Automatic aims for up to 165 Hz on Center and 60 Hz on side displays, depending on available modes. Resolution sets which refresh rates are available.")
            if title == "Follow head movement":
                ttk.Label(page, text="Workspace aim", style="LayoutGroup.TLabel").grid(
                    row=row, column=0, columnspan=3, sticky="w", pady=(gap, gap // 2))
                row += 1
                actions = ttk.Frame(page)
                actions.grid(row=row, column=0, columnspan=3, sticky="w")
                ttk.Button(actions, text="Capture camera aim", command=lambda: self.set_static(True)).pack(side="left")
                self.resume_tracking = ttk.Button(actions, text="Resume tracking", command=lambda: self.set_static(False))
                self.resume_tracking.pack(side="left", padx=(gap, 0))
                row += 1

            def wrap_hints(event, labels=hints):
                for label in labels:
                    label.configure(wraplength=max(1, event.width - 2 * gap))

            page.bind("<Configure>", wrap_hints)
            if title == "Follow head movement":
                self.angle_hint = add_hint()
            if title == "Windows desktop position" or (window_zones and title == "Display mode"):
                self.windows_hint = add_hint()
                if source_status is not None:
                    ttk.Label(page, textvariable=source_status, style="Status.TLabel").grid(
                        row=row, column=0, columnspan=3, sticky="w", pady=(gap, 0))
                    row += 1
                for label, callback, available in source_actions:
                    button = ttk.Button(page, text=label, command=lambda callback=callback: self.change_source(callback))
                    button.grid(row=row, column=0, columnspan=3, sticky="ew", pady=(gap, 0))
                    self.source_controls.append((button, available))
                    row += 1
        self.initial_section = {"Display": "Display mode", "Source": "Display mode",
                                "Tracking": "Follow head movement"}.get(initial_tab)
        if self.initial_section:
            self.toggle_section(self.initial_section)
        self.error = ttk.Label(glass.footer, style="Error.TLabel")
        glass.wrap(self.error)
        self.error.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, gap))
        self.error.grid_remove()
        for column in range(3):
            glass.footer.columnconfigure(column, weight=1)
        ttk.Button(glass.footer, text="Reset pose", command=self.reset_pose).grid(
            row=1, column=0, sticky="ew", padx=(0, gap))
        ttk.Button(glass.footer, text="Cancel", command=dialog.destroy).grid(
            row=1, column=1, sticky="ew", padx=(0, gap))
        ttk.Button(glass.footer, text="Apply layout", style="Apply.TButton", command=self.submit).grid(
            row=1, column=2, sticky="ew")
        self.canvas.bind("<Configure>", lambda _: self.draw())
        self.canvas.bind("<ButtonPress-1>", self.press)
        self.canvas.bind("<ButtonRelease-1>", self.release)
        self.canvas.bind("<Motion>", self.hover)
        self.canvas.bind("<Leave>", lambda _: self.gizmo.highlight(None) if self.gizmo.gesture is None else None)
        self.canvas.bind("<Destroy>", self.cancel_drag)
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        self.populate()
        self.publish()
        if initial_tab == "Identify":
            dialog.after_idle(self.identify)

    def update_headers(self):
        pane = self.data[self.role]
        for title, button in self.headers.items():
            label = title
            if title == "Display mode":
                source = "desktop_x" not in self.fields and self.role != self.virtual_home
                label = "Window source" if source else title
                label += f"   {pane['width']} x {pane['height']}"
                if not source and pane.get("refresh_hz"):
                    label += f" / {pane['refresh_hz']} Hz"
            elif title == "Size & shape" and self.last_diagonal:
                label += f"   {float(self.last_diagonal):.1f} in"
            expanded = title in self.expanded
            style = "Open.Expand.TButton" if expanded else "Expand.TButton"
            if self.high_contrast:
                style = "Nav.TButton"
                label = ("-   " if expanded else "+   ") + label
            if button.cget("text") != label or button.cget("style") != style:
                button.configure(text=label, style=style)

    def toggle_section(self, title):
        page = self.sections[title]
        if title in self.expanded:
            self.expanded.remove(title)
            page.grid_remove()
        else:
            self.expanded.add(title)
            page.grid()
        self.update_headers()
        self.glass.resize_to_content()
        if title in self.expanded:
            self.glass.reveal(page)

    def reset_pose(self):
        self.cancel_drag()
        pane = self.data[self.role]
        for key in ("x", "y", "depth", "yaw", "pitch", "roll"):
            pane[key] = self.base[self.role].get(key, 0)
            self.fields[key][1].state(["!invalid"])
        self.publish()
        self.update_offsets(force=True)
        for key in ("depth", "yaw", "pitch", "roll"):
            self.fields[key][0].set(f"{pane[key]:.6g}")
        self.field_change()

    def identify(self):
        if self.identify_timer is not None:
            self.canvas.after_cancel(self.identify_timer)
        self.identify_timer = self.canvas.after(3000, self.hide_numbers)
        self.draw()

    def hide_numbers(self):
        self.identify_timer = None
        self.canvas.delete("identity")

    def start_map_drag(self, role, event):
        if self.select(role) and not self.attached_side():
            self.drag = (0, 0, self.geometry(role), dict(self.data[role]))
            self.map_origin = event.x, event.y
            self.last_point = (0, 0)

    def move_on_map(self, event):
        if self.drag is not None:
            _, _, width, height = self.viewport()
            self.move_to((event.x - self.map_origin[0]) * width / self.map.winfo_width(),
                         (event.y - self.map_origin[1]) * height / self.map.winfo_height())

    def calibrate_display(self):
        from tkinter import simpledialog
        inches = simpledialog.askfloat("Calibrate physical screen",
                                       f"Active screen diagonal of {self.display.name}, in inches (exclude the bezel):",
                                       initialvalue=round(self.display.inches, 2), minvalue=1, maxvalue=500,
                                       parent=self.inspector)
        if inches is None:
            return
        try:
            self.read_fields()
            calibrated = self.detected_display.calibrated(inches)
            existing = load_preference(self.calibration_path, {})
            save({**existing, calibrated.identity: inches}, destination=self.calibration_path)
        except (ValueError, OSError) as error:
            self.show_error(error)
            return
        self.display = calibrated
        self.publish()
        self.populate()
        self.draw()

    def update_diagonal(self, *, force=False):
        from preview import diagonal_unit, frame_dimensions
        var, _ = self.fields["diagonal_inches"]
        if force or var.get() == self.last_diagonal:
            pane = self.data[self.role]
            selected = pane.get("diagonal_inches")
            if selected is None:
                width, height = frame_dimensions(self.role, pane, self.screen_width)
                unit = diagonal_unit(self.data, self.role, self.screen_width, self.display)
                selected = round(hypot(width / pane.get("frame_aspect_factor", 1), height) / unit, 1)
            label = f"{selected:g}"
            if var.get() != label:
                var.set(label)
            self.last_diagonal = label

    def describe_output(self):
        message = "Screen diagonal is measured face-on at zero depth offset. Positive depth brings the monitor closer."
        self.display_hint.configure(text=f"{self.display.name} · {self.display.inches:.1f} in {self.display.source}. {message}")

    def set_static(self, enabled):
        import numpy as np
        try:
            self.read_fields()
            eye = self.bridge.capture_eye() if enabled else self.bridge.eye()
            if eye is None:
                raise ValueError("Face the camera and wait for tracking, then capture again.")
        except ValueError as error:
            self.show_error(error)
            return
        self.eye = np.asarray(eye)
        self.data["Center"].pop("manual_eye", None)
        if enabled:
            self.data["Center"]["static_eye"] = self.eye.tolist()
        else:
            self.data["Center"].pop("static_eye", None)
        self.populate()
        self.publish()
        self.draw()

    def smart_align(self):
        from preview import smart_align
        self.finish_drag()
        try:
            self.read_fields()
            offsets = smart_align({r: self.data[r] for r in self.modes}, self.screen_width, self.eye)
        except ValueError as error:
            self.show_error(error, focus_field=True)
            return
        for role, (x, y) in offsets.items():
            self.data[role].update(x=x, y=y)
        self.publish()
        self.populate()
        self.draw()

    def duplicate(self, callback):
        try:
            self.read_fields()
        except ValueError as error:
            self.show_error(error, focus_field=True)
            return
        callback(self.glass, self.data, self.role, self.screen_width, self.eye)

    def move_gizmo(self, x, y, *, release=False):
        role = "Center" if self.attached_side() else self.role
        pane = self.data[role]
        field = self.gizmo.field
        _, _, w, h = self.viewport()
        if field == "pan":
            values = self.gizmo.update(x, y, (100/w, 100/h), release=release)
            if self.gizmo.dragged:
                guides = []
                previous = (pane["x"], pane["y"])
                a, b, d, e = self.gizmo.pan_bounds
                for axis, (lo, hi, span, key) in enumerate(((a, d, w, "x"), (b, e, h, "y"))):
                    delta = (values[axis]-self.gizmo.initial[axis])*span/100
                    diff, line = self.snap_axis(axis, (lo+delta, (lo+hi)/2+delta, hi+delta), role)
                    pane[key] = float(max(-100, min(100, values[axis]+diff*100/span)))
                    if line is not None:
                        guides.append((axis, line))
                if previous != (pane["x"], pane["y"]) or guides != self.guides:
                    self.guides = guides
                    self.publish(moved_role=role)
                    self.draw()
            return
        step = {"x": 100/w, "y": -100/h, "depth": 60/h}.get(field, 1)
        value = self.gizmo.update(x, y, step, release=release)
        _, _, low, high = PLACEMENT_FIELDS[field]
        if field == "roll" and not low <= value <= high:
            value = (value+180) % 360 - 180
        value = max(low, min(high, value))
        self.gizmo.value = value
        if value == pane.get(field, 0):
            return
        pane[field] = float(value)
        if role == self.role and field not in ("x", "y"):
            self.fields[field][0].set(str(round(value, 8)))
        self.publish(moved_role=role)
        self.draw()

    def change_source(self, callback):
        try:
            self.read_fields()
        except ValueError as error:
            self.show_error(error, focus_field=True)
            return
        if self.data != self.base and not self.glass.prompt(
                "Unsaved layout changes", "Apply your layout first to keep your changes.",
                confirm="Discard changes"):
            return
        callback(self.role)

    def show_error(self, error, *, focus_field=False):
        if isinstance(error, FieldError):
            self.fields[error.key][1].state(["invalid"])
        if focus_field and isinstance(error, FieldError):
            field = self.fields[error.key][1]
            section = self.field_sections.get(error.key)
            if section and section not in self.expanded:
                self.toggle_section(section)
            field.focus_set()
            field.selection_range(0, "end")
        self.error.configure(text=str(error))
        self.error.grid()
        self.glass.resize_to_content()
        if focus_field and isinstance(error, FieldError):
            self.glass.reveal(field)

    def constrain_position(self, role, pane):
        from preview import BoundedWorkspace, NEUTRAL, VIEW_HEIGHT, VIEW_WIDTH, placement_group
        group = placement_group(self.data, role)
        if group[0] != role:
            return
        panes = {r: self.data[r] for r in group if r in self.modes}
        panes[role] = pane
        workspace = BoundedWorkspace(panes, self.screen_width)
        dx, dy, _ = workspace.shifts[0]
        basis = pane.get("frame_basis", role)
        depth = PLACEMENT.get(basis, (0, 0, -.16, 0))[2] + pane.get("depth", 0)/100
        units = self.screen_width * (NEUTRAL[2]-depth) / NEUTRAL[2] / 100
        pane["x"] = max(-100, min(100, float(pane["x"] + dx/units)))
        pane["y"] = max(-100, min(100, float(pane["y"] + dy/units * VIEW_WIDTH/VIEW_HEIGHT)))

    def publish(self, *, moved_role=None):
        from preview import sync_frame_sizes
        sync_frame_sizes(self.data, self.screen_width, self.display)
        if moved_role is not None:
            self.constrain_position(moved_role, self.data[moved_role])
        if moved_role is None:
            self.outline_points.clear()
        else:
            from preview import placement_group
            for role in placement_group(self.data, moved_role):
                self.outline_points.pop(role, None)
        self.bridge.write({"panes": {r: self.data[r] for r in self.modes}, "eye": self.eye.tolist(),
                           "sources": {r: aspects(self.base[r])[0] for r in self.modes}})

    def populate(self):
        p = self.data[self.role]
        self.selected.set(self.role)
        if self.remove_selected is not None:
            self.remove_selected.state(["disabled" if self.role == "Center" else "!disabled"])
        for button, available in self.source_controls:
            button.state(["!disabled" if available(self.role) else "disabled"])
        if self.attached_side():
            hint = "The center handles move and rotate the hinged group. Change size under Size & shape."
        else:
            hint = "Drag a display to move it. Drag a ring to rotate. Positive depth brings it closer."
        self.placement_hint.configure(text=hint)
        static = self.data["Center"].get("static_eye") is not None
        self.resume_tracking.state(["!disabled" if static else "disabled"])
        self.angle_hint.configure(text="Static mode holds all monitors at the captured aim." if static else
                                  "The hinge sets this monitor's angle. Choose which movements it follows."
                                  if self.attached_side() else
                                  "Horizontal follows side-to-side head movement. Vertical follows up and down. Turn both off to hold the frame steady.")
        self.windows_hint.configure(text="Refresh rates depend on the selected resolution. Windows positions the virtual home automatically."
                                    if self.role == self.virtual_home else
                                    "Frame dimensions set the app window’s aspect ratio. Use Place a window on an app zone to assign its source."
                                    if "desktop_x" not in self.fields else "The center monitor anchors the Windows desktop at (0, 0)."
                                    if self.role == "Center" else
                                    "X and Y set where the pointer crosses between desktops. Leave blank for automatic placement.")
        modes = sorted(self.modes[self.role])
        ratio = resolution_ratio(p["width"], p["height"])
        filter_resolution = "resolution_ratio" in self.fields and (not self.virtual_home or self.role == self.virtual_home)
        if self.virtual_home:
            self.resolution_label.configure(text="Resolution" if filter_resolution else "Frame dimensions")
        for k,(var,field) in self.fields.items():
            if k == "diagonal_inches":
                aspect = aspects(p)[1]
                max_inches = min(self.display.width_mm/aspect, self.display.height_mm) * hypot(1, aspect) / 25.4
                presets = (10, 13.3, 15.6, 17.3, 19, 21.5, 24, 25, 27, 28, 32, 34, 38, 40, 42, 43, 49, 55, 65, 77, 83, 85)
                available = {v for v in presets if v <= max_inches}
                available.add(int(max_inches*10)/10)
                if "diagonal_inches" in p:
                    available.add(p["diagonal_inches"])
                field.configure(values=[f"{v:g}" for v in sorted(available) if v >= 1])
                self.describe_output()
                self.update_diagonal(force=True)
                continue
            if k == "resolution_ratio":
                if filter_resolution:
                    self.resolution_ratio_label.grid()
                    field.grid()
                    ratios = {resolution_ratio(w, h) for w, h in modes}
                    field.configure(values=[*(r for r in RATIOS[1:] if r in ratios), *sorted(ratios.difference(RATIOS))])
                else:
                    self.resolution_ratio_label.grid_remove()
                    field.grid_remove()
                value = ratio
            elif k == "resolution":
                field.configure(values=[f"{w} x {h}" for w,h in modes
                                        if not filter_resolution or resolution_ratio(w, h) == ratio])
                value = f"{p['width']} x {p['height']}"
            elif k == "refresh_hz":
                if self.virtual_home and self.role != self.virtual_home:
                    self.refresh_label.grid_remove()
                    field.grid_remove()
                else:
                    self.refresh_label.grid()
                    field.grid()
                choices = self.modes[self.role].get((p["width"],p["height"]), ())
                field.configure(values=["Automatic", *(f"{hz} Hz" for hz in sorted(choices) if hz > 1)])
                value = f"{p[k]} Hz" if p.get(k) is not None else "Automatic"
            elif k == "orientation":
                field.configure(values=ORIENTATIONS)
                value = ORIENTATIONS[p[k]]
                if p["width"] == p["height"]:
                    self.orientation_label.grid_remove()
                    field.grid_remove()
                else:
                    self.orientation_label.grid()
                    field.grid()
            else:
                if k == "ratio": field.configure(values=RATIOS)
                if k in ("x","y","depth","yaw","pitch","roll"):
                    field.configure(state="disabled" if self.attached_side() else "normal")
                if k in ("desktop_x","desktop_y"): field.configure(state="disabled" if self.role=="Center" else "normal")
                value = 0 if k in ("desktop_x", "desktop_y") and self.role == "Center" else p.get(k, 0)
            if k in ("depth", "yaw", "pitch", "roll"):
                value = f"{value:.6g}"
            var.set("" if value is None else value)
        self.update_offsets(force=True)

    def update_offsets(self, *, force=False):
        self.update_headers()
        self.outline(self.role)
        center, _ = self.projected_frames[self.role]
        _, _, w, h = self.viewport()
        for key, pixel, span in zip(("x", "y"), center, (w, h)):
            var = self.fields[key][0]
            if force or var.get() == self.last_offsets.get(key):
                value = f"{(pixel/span-.5)*100:.4f}".rstrip("0").rstrip(".")
                self.last_offsets[key] = value
                var.set(value)

    def read_fields(self, *, select_diagonal=False):
        v = {k:var.get() for k,(var,_) in self.fields.items()}
        p = dict(self.data[self.role])
        for key in PLACEMENT_FIELDS:
            if key in ("x", "y", "scale"):
                continue
            if key == "curvature" or v[key] != f"{p.get(key, 0):.6g}":
                p[key] = placement_value(key, v[key], from_text=True)
        p.update(orbit_horizontal=v["orbit_horizontal"], orbit_vertical=v["orbit_vertical"])
        p["width"],p["height"] = map(int,v["resolution"].split(" x "))
        available = self.modes[self.role].get((p["width"],p["height"]), ())
        chosen = None if v.get("refresh_hz", "Automatic") == "Automatic" else int(v["refresh_hz"].removesuffix(" Hz"))
        # A new resolution can have a different mode list.
        if "refresh_hz" in v and (not self.virtual_home or self.role == self.virtual_home):
            p["refresh_hz"] = chosen if chosen in available else None
        p.update(ratio=v["ratio"],orientation=ORIENTATIONS.index(v["orientation"]))
        if self.role != "Center" and "desktop_x" in v:
            for key, label in (("desktop_x", "Desktop X"), ("desktop_y", "Desktop Y")):
                try:
                    p[key] = int(v[key]) if v[key].strip() else None
                except ValueError:
                    raise FieldError(key, f"Enter {label} in whole pixels or leave it blank for automatic placement.") from None
            p["auto_alignment_version"] = 1
        validate(p)
        diagonal = v["diagonal_inches"]
        resized = select_diagonal or diagonal != self.last_diagonal
        if resized:
            try:
                inches = float(diagonal.strip().removesuffix("in").strip().replace(",", "."))
                if not isfinite(inches) or not 1 <= inches <= 500:
                    raise ValueError
            except ValueError:
                raise FieldError("diagonal_inches", "Enter a screen diagonal from 1 to 500 inches.") from None
            from preview import size_pane_inches
            visible = {r: self.data[r] for r in self.modes}
            p = size_pane_inches({**visible, self.role: p}, self.role, self.screen_width, self.eye, self.display, inches)
        changed_offsets = [k for k in ("x", "y") if v[k] != self.last_offsets[k]]
        if p != self.data[self.role]:
            from preview import sync_frame_sizes
            sync_frame_sizes({**self.data, self.role: p}, self.screen_width, self.display)
        if changed_offsets and not self.attached_side():
            from preview import VIEW_WIDTH, VIEW_HEIGHT, project, surface_midpoint, workspace_world
            group = {r: self.data[r] for r in self.modes}
            group[self.role] = p
            surface = workspace_world(group, self.screen_width, self.eye)[self.role]
            pivot = project(surface_midpoint(surface), self.screen_width)[0]
            for key, pixel, span in zip(("x", "y"), pivot, (VIEW_WIDTH, VIEW_HEIGHT)):
                if key in changed_offsets:
                    target = placement_value(key, v[key], from_text=True)
                    p[key] = placement_value(key, float(p[key] + target - (pixel/span-.5)*100))
        if p != self.data[self.role]:
            self.constrain_position(self.role, p)
        for _, field in self.fields.values():
            field.state(["!invalid"])
        if self.error.winfo_manager():
            self.error.grid_remove()
            self.glass.resize_to_content()
        if p != self.data[self.role]:
            self.data[self.role] = p
            self.publish()
        if resized:
            self.update_diagonal(force=True)
            self.describe_output()
        self.update_offsets(force=True)

    def field_change(self, event=None):
        ratio_field = self.fields.get("resolution_ratio")
        resolution, resolution_field = self.fields["resolution"]
        ratio_changed = event is not None and ratio_field is not None and event.widget == ratio_field[1]
        previous_resolution = resolution.get()
        if ratio_changed:
            p = self.data[self.role]
            w, h = min((size for size in self.modes[self.role] if resolution_ratio(*size) == ratio_field[0].get()),
                       key=lambda size: (abs(size[1] - p["height"]), abs(size[0] - p["width"]), size))
            resolution.set(f"{w} x {h}")
        try:
            self.read_fields(select_diagonal=event is not None and event.widget == self.fields["diagonal_inches"][1])
        except ValueError as exc:
            if ratio_changed:
                resolution.set(previous_resolution)
                ratio_field[0].set(resolution_ratio(*map(int, previous_resolution.split(" x "))))
            self.show_error(exc)
            return
        if ratio_changed or (event is not None and event.widget in
                             (resolution_field, self.fields["orientation"][1], self.fields["ratio"][1])):
            self.populate()
        self.draw()

    def best_size(self):
        from preview import best_pane_scale, diagonal_unit, frame_dimensions, size_pane_inches

        self.finish_drag()
        try:
            self.read_fields()
            panes = {role: self.data[role] for role in self.modes}
            pane = panes[self.role]
            width, height = frame_dimensions(self.role, dict(pane, scale=100), self.screen_width)
            unit = diagonal_unit(panes, self.role, self.screen_width, self.display)
            base_inches = hypot(width / pane.get("frame_aspect_factor", 1), height) / unit
            panes[self.role] = size_pane_inches(panes, self.role, self.screen_width, self.eye, self.display, base_inches)
            scale = best_pane_scale(panes, self.role, self.modes, self.screen_width, self.eye)
            if scale is None:
                raise ValueError("No size fits here. Move the monitor or adjust its angle and try again.")
        except ValueError as exc:
            self.show_error(exc, focus_field=True)
            return
        inches = base_inches * scale / 100
        self.data[self.role] = size_pane_inches(self.data, self.role, self.screen_width, self.eye, self.display, inches)
        self.publish()
        self.populate()
        self.draw()

    def select(self, role):
        self.cancel_drag()
        self.gizmo.highlight(None)
        try: self.read_fields()
        except ValueError as exc:
            self.selected.set(self.role)
            self.show_error(exc, focus_field=True)
            return False
        self.role = role
        self.populate()
        self.draw()
        return True

    def viewport(self):
        return 0, 0, max(1,self.canvas.winfo_width()), max(1,self.canvas.winfo_height())

    def attached_side(self):
        return hinged_side(self.data, self.role)

    def outline(self, role, values=None):
        import numpy as np
        from preview import workspace_world, project, surface_columns, VIEW_WIDTH, VIEW_HEIGHT
        _,_,w,h = self.viewport()
        factor = (w/VIEW_WIDTH,h/VIEW_HEIGHT)
        if values is not None:
            panes = {r: self.data[r] for r in self.modes}
            world = workspace_world({**panes, role: values}, self.screen_width, self.eye)
            return project(world[role], self.screen_width).astype(float) * factor
        if self.outline_size != (w,h):
            self.outline_points.clear()
            self.outline_size = (w,h)
        if role not in self.outline_points:
            panes = {r: self.data[r] for r in self.modes}
            world = workspace_world(panes, self.screen_width, self.eye)
            for r, q in world.items():
                if r in self.outline_points:
                    continue
                self.outline_points[r] = project(q,self.screen_width).astype(float)*factor
                columns = surface_columns(q)
                # Use the tangent and the vertical edge at the surface midpoint,
                # including the center of the arc on curved monitors.
                mid = len(columns)//2
                middle = columns.mean(axis=0) if len(columns) == 2 else columns[mid]
                pivot = middle.mean(axis=0)
                right = (columns[min(mid+1,len(columns)-1)]-columns[mid-1]).mean(axis=0)
                points = project(np.array([pivot, pivot+right*.01, pivot+(middle[1]-middle[0])*.01]),
                                 self.screen_width).astype(float)*factor
                self.projected_frames[r] = points[0], points[1:]-points[0]
        return self.outline_points[role]

    def quad(self, role, values=None):
        outline = self.outline(role, values)
        columns = len(outline) // 2
        return outline[[0, columns-1, columns, -1]]

    def geometry(self, role):
        q = self.outline(role)
        return (*q.min(axis=0), *q.max(axis=0))

    def draw(self):
        c = self.canvas
        l,t,w,h = self.viewport()
        if getattr(self, "grid_size", None) != (w,h):
            c.delete("grid")
            for i in range(1,20):
                color = "#41514e" if i==10 else "#263330"
                c.create_line(l+i*w/20,t,l+i*w/20,t+h,fill=color,tags="grid")
                c.create_line(l,t+i*h/20,l+w,t+i*h/20,fill=color,tags="grid")
            c.tag_lower("grid")
            self.grid_size = (w,h)
        if not hasattr(self, "outlines"):
            self.outlines = {r: c.create_polygon(0,0,0,0,0,0,fill="") for r in self.modes}
            self.guide_lines = [c.create_line(0,0,0,0,fill=self.selection_color,dash=(4,3)) for _ in range(2)]
        for role, outline in self.outlines.items():
            active = role == self.role
            c.coords(outline, *self.outline(role).ravel())
            c.itemconfigure(outline, outline=self.selection_color if active else self.outline_color, width=3 if active else 1)
            if role in self.close_buttons:
                x, y = self.quad(role)[1]
                c.coords(self.close_buttons[role],
                         max(self.close_size, min(w, x - self.close_inset)),
                         max(0, min(h - self.close_size, y + self.close_inset)))
        for role in self.modes:
            c.tag_raise(self.outlines[role])
        c.tag_raise(self.outlines[self.role])
        boxes = {}
        for role in self.modes:
            left, top, right, bottom = self.geometry(role)
            boxes[role] = (left / w, top / h, right / w, bottom / h)
        self.map.show(boxes, self.role)
        bounds = self.geometry(self.role)
        center, directions = self.projected_frames[self.role]
        self.gizmo.draw(center, bounds, self.viewport(), directions)
        if self.identify_timer is not None:
            c.delete("identity")
            for role in self.modes:
                left, top, right, bottom = self.geometry(role)
                marker = c.create_text((left + right) / 2, (top + bottom) / 2,
                                       text=f"{ALL_ROLES.index(role) + 1}   {role}", tags="identity",
                                       fill=TEXT, font=("Segoe UI", 22, "bold"))
                box = c.create_rectangle(*c.bbox(marker), fill=BG, outline=self.selection_color, tags="identity")
                c.tag_lower(box, marker)
        self.update_offsets()
        self.update_diagonal()
        for axis,item in enumerate(self.guide_lines):
            pos = dict(self.guides).get(axis)
            c.itemconfigure(item,state="hidden" if pos is None else "normal")
            if pos is not None:
                c.coords(item,*((pos,t,pos,t+h) if axis==0 else (l,pos,l+w,pos)))
                c.tag_raise(item)

    def press(self,event):
        # Catcher and canvas presses must never leave two pointer timers alive.
        if self.drag is not None or self.gizmo.gesture is not None:
            self.finish_drag()
        c = self.canvas
        x,y = event.x,event.y
        import cv2
        import numpy as np
        target = self.gizmo.hit(x, y)
        if target:
            try:
                self.read_fields()
            except ValueError as error:
                self.show_error(error, focus_field=True)
                return
            role = "Center" if self.attached_side() else self.role
            if target[0] == "pan":
                self.gizmo.pan_bounds = self.geometry(role)
                value = (self.data[role]["x"], self.data[role]["y"])
            else:
                value = self.data[role].get(target[0], 0)
            self.gizmo.begin(target, x, y, value)
            c.focus_set()
            c.configure(cursor="fleur" if target[0] == "pan" else "crosshair")
            self.drag_timer = c.after(15, self.follow_pointer)
            return
        role = next((r for r in (self.role, *(r for r in reversed(self.modes) if r != self.role))
            if cv2.pointPolygonTest(self.outline(r).astype(np.float32), (float(x),float(y)),False)>=0),None)
        if role is None or not self.select(role): return
        if self.attached_side(): return
        c.focus_set()
        self.drag = (x,y,self.geometry(role),dict(self.data[role]))
        self.last_point = (x,y)
        c.configure(cursor="fleur")
        self.drag_timer = c.after(15, self.follow_pointer)

    def follow_pointer(self):
        # Grid lines and transparent pane interiors belong to different HWNDs.
        # Sample the desktop pointer through the whole gesture, including release.
        import win32api
        self.drag_timer = None
        if not self.drag and self.gizmo.gesture is None:
            return
        x,y = win32api.GetCursorPos()
        x, y = x-self.canvas.winfo_rootx(), y-self.canvas.winfo_rooty()
        if win32api.GetAsyncKeyState(1) & 0x8000:
            self.move_to(x, y)
            self.drag_timer = self.canvas.after(15, self.follow_pointer)
        else:
            self.end_move(x, y)
            self.finish_drag()

    def snap_axis(self,axis,anchors,active_role=None):
        if not self.snap.get(): return 0,None
        l,t,w,h = self.viewport()
        origin,span = (l,w) if axis==0 else (t,h)
        targets = [origin+i*span/20 for i in range(21)]
        active_role = active_role or self.role
        for role in self.modes:
            if role == active_role: continue
            if active_role == "Center" and hinged_side(self.data, role):
                continue
            box = self.geometry(role)
            lo,hi = box[axis],box[axis+2]
            targets.extend((lo,hi,(lo+hi)/2))
        dist,target = min(((v-a,v) for a in anchors for v in targets),key=lambda pair:abs(pair[0]))
        return (dist,target) if abs(dist)<=6 else (0,None)

    def move(self,event):
        self.move_to(event.x_root-self.canvas.winfo_rootx(),event.y_root-self.canvas.winfo_rooty())

    def hover(self, event):
        if not self.drag and self.gizmo.gesture is None:
            self.gizmo.highlight(self.gizmo.hit(event.x, event.y))

    def move_to(self, pointer_x, pointer_y):
        if self.gizmo.gesture is not None:
            self.move_gizmo(pointer_x, pointer_y)
            return
        if not self.drag: return
        if self.last_point == (pointer_x,pointer_y): return
        self.last_point = (pointer_x,pointer_y)
        x,y,(a,b,d,e),p = self.drag
        _,_,w,h = self.viewport()
        dx,dy = pointer_x-x,pointer_y-y
        cx,cy = (a+d)/2,(b+e)/2
        out = self.data[self.role]
        self.guides = []
        for axis,anchors in enumerate(((a+dx,cx+dx,d+dx),(b+dy,cy+dy,e+dy))):
            diff,target = self.snap_axis(axis,anchors)
            if axis==0: dx+=diff
            else: dy+=diff
            if target is not None:self.guides.append((axis,target))
        out["x"] = float(max(-100,min(100,p["x"]+100*dx/w)))
        out["y"] = float(max(-100,min(100,p["y"]+100*dy/h)))
        self.publish(moved_role=self.role)
        self.draw()

    def release(self,event):
        self.end_move(event.x_root-self.canvas.winfo_rootx(), event.y_root-self.canvas.winfo_rooty())
        self.finish_drag()

    def end_move(self, x, y):
        if self.gizmo.gesture is not None:
            self.move_gizmo(x, y, release=True)
        else:
            self.move_to(x, y)

    def cancel_drag(self, event=None):
        if event is not None and event.widget is not self.canvas:
            return
        if self.drag_timer is not None:
            self.canvas.after_cancel(self.drag_timer)
            self.drag_timer = None
        self.drag = None
        self.gizmo.gesture = None
        self.guides = []

    def finish_drag(self):
        self.cancel_drag()
        self.gizmo.highlight(None)
        self.canvas.configure(cursor="")
        self.draw()

    def submit(self):
        try:
            self.read_fields()
            self.apply(self.data)
        except (ValueError,OSError,RuntimeError) as exc:
            self.show_error(exc, focus_field=True)
            return
        self.win.destroy()


def edit(parent, settings, resolutions, apply, screen_width, output_area, bridge,
         position, projector, on_move, *, add_monitor=None, remove_monitor=None, window_zones=False,
         initial_role="Center", initial_tab=None, source_actions=(), source_status=None, virtual_home=None,
         duplicate_monitor=None, physical_display=None):
    import win32gui, win32con
    # Color-keyed pixels pass mouse input through on Windows. A second, nearly
    # transparent input surface receives drags in the open interiors of panes.
    catcher = tk.Toplevel(parent)
    try:
        dialog = tk.Toplevel(catcher)
        l,t,r,b = output_area
        for window in (catcher,dialog):
            window.overrideredirect(True)
            window.attributes("-toolwindow",True)
            window.attributes("-topmost",True)
            window.geometry(f"{r-l}x{b-t}")
        catcher.configure(bg="black")
        catcher.attributes("-alpha",.01)
        dialog.title("Edit layout")
        dialog.attributes("-transparentcolor","#fe00fd")
        def choose_source(callback, role):
            # Release the full-screen layout input surface before opening the picker or switching modes.
            dialog.destroy()
            parent.after_idle(callback, role)

        editor = LayoutEditor(
            dialog, settings, resolutions, apply, screen_width, bridge, on_move,
            add_monitor, remove_monitor, window_zones, initial_role=initial_role, initial_tab=initial_tab,
            source_actions=[(label, lambda role, callback=callback: choose_source(callback, role), available)
                            for label, callback, available in source_actions],
            source_status=source_status, virtual_home=virtual_home, duplicate_monitor=duplicate_monitor,
            physical_display=physical_display)
        dialog.configure(bg="#fe00fd")
        owner = projector
        for window in (catcher,dialog):
            window.update_idletasks()
            hwnd = win32gui.GetAncestor(window.winfo_id(),win32con.GA_ROOT)
            if window is catcher:
                style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
                win32gui.SetWindowLong(hwnd, win32con.GWL_EXSTYLE, style | 0x08000000)
            win32gui.SetWindowLong(hwnd, win32con.GWL_HWNDPARENT, owner)
            win32gui.SetWindowPos(hwnd,win32con.HWND_TOPMOST,l,t,r-l,b-t,win32con.SWP_SHOWWINDOW)
            owner = hwnd
        for sequence,handler in (("<Motion>",editor.hover), ("<ButtonPress-1>",editor.press),
                                 ("<ButtonRelease-1>",editor.release)):
            catcher.bind(sequence,handler)
        catcher.bind("<Escape>",lambda _:dialog.destroy())
        editor.glass.show(*position, output_area, owner)
        if editor.initial_section:
            dialog.after_idle(editor.glass.reveal, editor.sections[editor.initial_section])
        parent.wait_window(dialog)
    finally:
        bridge.write(None)
        if catcher.winfo_exists(): catcher.destroy()
