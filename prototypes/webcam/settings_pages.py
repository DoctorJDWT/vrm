"""Settings controls and pages shared by the VRM workspace modes."""
import tkinter as tk
from tkinter import ttk
from math import isfinite

import monitor_settings as ms

SECTIONS = ("Displays", "Performance", "Tracking & input", "Appearance", "General", "Help & recovery", "Saved layouts", "Manual viewer position")


def remembered_page(value):
    aliases = {"Workspace": "Displays", "Displays & performance": "Displays",
               "Advanced": "Performance", "Quick tutorial": "Help & recovery"}
    if not isinstance(value, str):
        return SECTIONS[0]
    return value if value in SECTIONS else aliases.get(value, SECTIONS[0])


def build_display_picker(parent, widgets, settings, devices, screen_width, adjust, window_mode, hybrid_home):
    from preview import NEUTRAL, VIEW_HEIGHT, VIEW_WIDTH, project, workspace_world
    from workspace_styles import high_contrast_colors

    active = "Center"

    def choose(role, event):
        nonlocal active
        active = role
        picker.set(active)
        refresh()

    overview = ms.DisplayMap(parent, widgets.panel, choose, high_contrast_colors())
    overview.configure(height=widgets.panel.px(110))
    overview.grid(sticky="ew", pady=(0, widgets.gap))
    row = ttk.Frame(parent)
    row.grid(sticky="ew", pady=(0, widgets.gap))
    row.columnconfigure(0, weight=1)
    picker = ttk.Combobox(row, state="readonly", values=list(devices), width=10)
    picker.set(active)
    picker.grid(row=0, column=0, sticky="ew", padx=(0, widgets.gap))
    picker.bind("<<ComboboxSelected>>", lambda event: choose(picker.get(), event))
    ttk.Button(row, text="Identify", command=lambda: widgets.run_action(
        lambda: adjust(active, "Identify"))).grid(row=0, column=1)
    summary = ttk.Label(parent, style="Status.TLabel")
    widgets.panel.wrap(summary)
    summary.grid(sticky="ew", pady=(0, widgets.gap))
    edit, mode = widgets.action_row(parent, (
        ("Edit zone layout" if window_mode else "Edit monitor layout", lambda: adjust(active)),
        ("Display mode", lambda: adjust(active, "Display")),
    ))
    edit.configure(style="Apply.TButton")

    def refresh():
        panes = {role: settings[role] for role in devices}
        world = workspace_world(panes, screen_width, panes["Center"].get("static_eye") or NEUTRAL)
        boxes = {}
        for role, surface in world.items():
            points = project(surface, screen_width) / (VIEW_WIDTH, VIEW_HEIGHT)
            boxes[role] = (*points.min(axis=0), *points.max(axis=0))
        overview.show(boxes, active)
        pane = panes[active]
        source = window_mode and active != hybrid_home
        mode.configure(text="Window source" if source else "Display mode")
        rate = pane.get("refresh_hz")
        detail = "Window zone" if source else f"{rate} Hz" if rate else "Automatic refresh"
        summary.configure(text=f"{pane['width']} x {pane['height']}   /   {detail}")

    refresh()
    return refresh


def manual_viewer_eye(distance, offset, height):
    values = tuple(map(float, (distance, offset, height)))
    if not all(isfinite(value) for value in values):
        raise ValueError("Enter finite measurements in centimeters.")
    distance, offset, height = values
    if not 20 <= distance <= 1500 or abs(offset) > 1500 or abs(height) > 1500:
        raise ValueError("Distance must be 20–1500 cm; offsets must be within ±1500 cm.")
    return [offset / 100, -height / 100, distance / 100]


def build_manual_viewer(section, widgets, settings, align, resume):
    from workspace_styles import BG, ACCENT, TEXT, MUTED

    center = settings["Center"]
    eye = center.get("static_eye") if center.get("manual_eye") else None
    initial = (eye[2]*100, eye[0]*100, -eye[1]*100) if eye else (83, 0, 0)
    fields = [tk.StringVar(section, value=f"{value:g}") for value in initial]
    canvas = tk.Canvas(section, height=widgets.panel.px(156), bg=BG, highlightthickness=0)
    canvas.grid(sticky="ew", pady=(0, widgets.gap))

    def draw(*_):
        canvas.delete("all")
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width < 20:
            return
        try:
            x, y, distance = manual_viewer_eye(*(field.get() for field in fields))
        except ValueError:
            x, y, distance = 0, 0, .83
        for index, title in enumerate(("TOP VIEW", "SIDE VIEW")):
            left = index * width / 2
            middle = left + width / 4
            span = width / 4
            canvas.create_text(middle, 12, text=title, fill=MUTED, font=("Segoe UI", 8))
            if index == 0:
                screen_y = height * .25
                canvas.create_rectangle(middle-span*.7, screen_y-4, middle+span*.7, screen_y+4, outline=TEXT, width=2)
                eye_x = middle + span*.72*x/max(distance, abs(x), .2)
                eye_y = height*(.58 + .19*distance/(distance+1))
                canvas.create_line(middle, screen_y, eye_x, eye_y, fill=ACCENT, dash=(3, 3))
            else:
                screen_x = left + span*.34
                screen_y = height*.5
                canvas.create_rectangle(screen_x-3, screen_y-24, screen_x+3, screen_y+24, outline=TEXT, width=2)
                eye_x = left + span*(1.1+.55*distance/(distance+1))
                eye_y = screen_y + height*.27*y/max(distance, abs(y), .2)
                canvas.create_line(screen_x, screen_y, eye_x, eye_y, fill=ACCENT, dash=(3, 3))
            canvas.create_oval(eye_x-7, eye_y-7, eye_x+7, eye_y+7, outline=ACCENT, width=2)
            canvas.create_arc(eye_x-14, eye_y+7, eye_x+14, eye_y+30, start=0, extent=180, style="arc", outline=ACCENT, width=2)
            canvas.create_text(middle, height-10, text="Offset / distance" if index == 0 else "Eye height / distance", fill=MUTED, font=("Segoe UI", 8))

    canvas.bind("<Configure>", draw)
    for field in fields:
        field.trace_add("write", draw)
    for label, field in zip(("Viewing distance (cm)", "Left − / right + (cm)", "Below − / above + TV center (cm)"), fields):
        row = ttk.Frame(section)
        row.grid(sticky="ew", pady=(0, widgets.gap))
        row.columnconfigure(0, weight=1)
        ttk.Label(row, text=label).grid(row=0, column=0, sticky="w")
        ttk.Entry(row, textvariable=field, width=9).grid(row=0, column=1, sticky="e")
    status = tk.StringVar(section, value="Manual alignment active" if eye else "Camera / captured aim")
    ttk.Label(section, textvariable=status, style="Status.TLabel").grid(sticky="w", pady=(0, widgets.gap))

    def apply():
        try:
            align(manual_viewer_eye(*(field.get() for field in fields)))
        except (ValueError, OSError) as error:
            widgets.panel.prompt("Manual viewer position", str(error))
            return
        status.set("Manual alignment active")

    def use_camera():
        try:
            resume()
        except (ValueError, OSError) as error:
            widgets.panel.prompt("Camera tracking", str(error))
            return
        status.set("Camera tracking active")

    widgets.action_row(section, (("Align monitors", apply), ("Use camera tracking", use_camera)))
    widgets.hint(section, "Measure from the active TV image center, not the floor. Manual alignment aims each monitor independently; camera input is not needed for alignment.")


class SettingsWidgets:
    def __init__(self, panel, run_action):
        self.panel = panel
        self.gap = panel.px(6)
        self.run_action = run_action

    def hint(self, parent, message):
        label = ttk.Label(parent, text=message, style="Status.TLabel")
        self.panel.wrap(label)
        label.grid(sticky="ew", pady=(0, self.gap))

    def action(self, parent, text, command, *, style="TButton"):
        button = ttk.Button(parent, text=text, command=lambda: self.run_action(command), style=style)
        button.grid(sticky="w", pady=(0, self.gap))
        return button

    def switch(self, parent, label, variable, command=None):
        control = ttk.Checkbutton(parent, text=label, variable=variable, style="Switch.TCheckbutton",
                                  command=(lambda: self.run_action(command)) if command else None)
        control.grid(sticky="w", pady=(0, self.gap))
        return control

    def action_row(self, parent, actions):
        row = ttk.Frame(parent)
        row.grid(sticky="ew", pady=(0, self.gap))
        buttons = [ttk.Button(row, text=label, command=lambda command=command: self.run_action(command))
                   for label, command in actions]
        for column, button in enumerate(buttons):
            row.columnconfigure(column, weight=1)
            button.grid(row=0, column=column, sticky="ew", padx=(self.gap if column else 0, 0))
        required_width = sum(button.winfo_reqwidth() for button in buttons) + self.gap * (len(buttons) - 1)
        was_stacked = False

        def reflow(event):
            nonlocal was_stacked
            stacked = event.width < required_width
            if stacked == was_stacked:
                return
            was_stacked = stacked
            for index, button in enumerate(buttons):
                if stacked:
                    button.grid_configure(row=index, column=0, columnspan=len(buttons),
                                          padx=0, pady=(self.gap if index else 0, 0))
                else:
                    button.grid_configure(row=0, column=index, columnspan=1,
                                          padx=(self.gap if index else 0, 0), pady=0)

        row.bind("<Configure>", reflow)
        return buttons


def build_saved_layouts(layouts_section, widgets, screen_width, current_layout, apply_saved_layout):
    """Build the preset gallery and return its selection refresh callback."""
    layouts_path = ms.PATH.with_name("saved-layouts.json")
    widgets.hint(layouts_section, "Select a preview to apply it.")
    thumbnails = ttk.Frame(layouts_section)
    thumbnails.grid(row=2, sticky="ew")
    gap = widgets.gap
    panel = widgets.panel
    tiles = []
    thumbnails.columnconfigure(0, weight=1)

    def highlight_layout():
        current = current_layout()
        for entry, tile in zip(layouts, tiles):
            active = entry["panes"] == current
            tile.configure(style="Apply.TButton" if active else "TButton",
                           text=tile.layout_label + (" (current)" if active else ""))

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
        current = current_layout()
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
            "Rename layout", "Layout name", parent=layouts_section, initialvalue=layouts[index]["name"])
        if name and name.strip():
            update_layouts([*layouts[:index], {"name": name.strip(), "panes": layout}, *layouts[index + 1:]], index)

    def draw_layouts():
        for tile in tiles:
            tile.master.destroy()
        tiles.clear()
        for index, entry in enumerate(layouts):
            layout = entry["panes"]
            label = entry["name"]
            image = ms.layout_thumbnail(thumbnails, layout, screen_width, panel.px(60), panel.px(34))
            card = ttk.Frame(thumbnails)
            card.grid(row=index, column=0, sticky="ew", pady=(0, gap))
            card.columnconfigure(0, weight=1)
            tile = ttk.Button(card, text=label, image=image, compound="left", width=10,
                              command=lambda layout=layout: widgets.run_action(lambda: apply_saved_layout(layout)))
            tile.layout_label = label
            tile.layout_image = image
            tile.bind("<Return>", lambda event: event.widget.invoke())
            tile.grid(row=0, column=0, sticky="ew", padx=(0, gap))
            actions = ttk.Frame(card)
            actions.grid(row=0, column=1, sticky="ew")
            actions.columnconfigure((0, 1), weight=1)
            ttk.Button(actions, text="Rename", command=lambda layout=layout, index=index: widgets.run_action(
                lambda: edit_layout_name(layout, index))).grid(row=0, column=0, sticky="ew", padx=(0, gap))
            ttk.Button(actions, text="Remove", command=lambda index=index: widgets.run_action(
                lambda: update_layouts(layouts[:index] + layouts[index + 1:], index))).grid(row=0, column=1, sticky="ew")
            tiles.append(tile)

            def reflow(event, tile=tile, actions=actions):
                narrow = event.width < panel.px(375)
                tile.grid_configure(padx=(0, 0 if narrow else gap))
                actions.grid_configure(row=int(narrow), column=0 if narrow else 1,
                                       pady=(gap if narrow else 0, 0))

            card.bind("<Configure>", reflow)
        highlight_layout()

    save_layout_button = widgets.action(layouts_section, "Save current layout", save_current_layout)
    save_layout_button.grid_configure(row=1)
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

    return highlight_layout


def build_tutorial(section, widgets, tutorial, *, window_mode, hybrid_home, single_pane, verify, recenter, adjust):
    try_tracking = section(tutorial, "1. Try head tracking")
    widgets.hint(try_tracking, "Face the screen and select Recenter. Close Settings, then lean gently left or right "
                       "to see the workspace respond. Reopen Settings from the VRM tray icon to continue.")
    widgets.action(try_tracking, "Recenter", recenter)

    try_layout = section(tutorial, "2. Preview a new layout")
    surface = "zone" if window_mode else "monitor"
    widgets.hint(try_layout, f"In Displays, select a {surface} and edit the layout. Drag it to move it or use the rotation rings. "
                     "Open Size & shape to resize or curve it. Select Apply layout to keep changes or Cancel to discard them.")
    widgets.action(try_layout, f"Edit {surface} layout", adjust)

    try_apps = section(tutorial, "3. Move an app")
    if window_mode:
        desktop = "virtual home display" if hybrid_home else "main desktop zone"
        widgets.hint(try_apps, f"Close Settings and open an app on the {desktop}. Click + in an empty zone and select "
                       "the app. Ctrl+click a filled zone to pick a different app, or drag its title bar to move it.")
        if single_pane:
            widgets.hint(try_apps, "Use Add zone in the layout editor if your layout only has the desktop.")
    else:
        widgets.hint(try_apps, "Close Settings and open an app. Drag its title bar from one VRM monitor to another.")
        if single_pane and not verify:
            widgets.hint(try_apps, "Use Add monitor in the layout editor if your layout only has one monitor.")

    explore = section(tutorial, "4. Explore more")
    widgets.hint(explore, "Choose a background in Options > Appearance. " + (
        "In Tracking, turn on Enable hand gestures and choose Calibrate pointing to try hand controls."
        if window_mode else
        "In Options > Performance, turn on Show FPS overlay to see how often each monitor updates."
    ))
    widgets.hint(explore, "Use Close workspace in the VRM tray menu, or press Ctrl+Alt+F12, to return to your physical desktop.")
