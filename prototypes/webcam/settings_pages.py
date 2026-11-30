"""Settings controls and pages shared by the VRM workspace modes."""
from tkinter import ttk

import monitor_settings as ms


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
        row.grid(sticky="ew")
        buttons = [ttk.Button(row, text=label, command=lambda command=command: self.run_action(command))
                   for label, command in actions]
        for column, button in enumerate(buttons):
            row.columnconfigure(column, weight=1)
            button.grid(row=0, column=column, sticky="ew", padx=(self.gap if column else 0, 0))
        required_width = sum(button.winfo_reqwidth() for button in buttons) + self.gap * (len(buttons) - 1)

        def reflow(event):
            stacked = event.width < required_width
            for index, button in enumerate(buttons):
                if stacked:
                    button.grid_configure(row=index, column=0, columnspan=len(buttons),
                                          padx=0, pady=(self.gap if index else 0, 0))
                else:
                    button.grid_configure(row=0, column=index, columnspan=1,
                                          padx=(self.gap if index else 0, 0), pady=0)

        row.bind("<Configure>", reflow)


def build_saved_layouts(layouts_section, widgets, screen_width, current_layout, apply_saved_layout):
    """Build the preset gallery and return its selection refresh callback."""
    layouts_path = ms.PATH.with_name("saved-layouts.json")
    widgets.hint(layouts_section, "Select a saved layout to apply it. Save current layout creates a new preset from the active layout.")
    thumbnails = ttk.Frame(layouts_section)
    thumbnails.grid(sticky="ew")
    gap = widgets.gap
    panel = widgets.panel
    tiles = []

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
            image = ms.layout_thumbnail(thumbnails, layout, screen_width, panel.px(80), panel.px(45))
            card = ttk.Frame(thumbnails)
            tile = ttk.Button(card, text=label, image=image, compound="top",
                              command=lambda layout=layout: widgets.run_action(lambda: apply_saved_layout(layout)))
            tile.layout_label = label
            tile.layout_image = image
            tile.bind("<Return>", lambda event: event.widget.invoke())
            tile.grid(sticky="ew", pady=(0, gap))
            widgets.action_row(card, (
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
    save_layout_button = widgets.action(layouts_section, "Save current layout", save_current_layout)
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
    widgets.hint(try_layout, f"In the layout editor, drag a {surface} to move it or drag a corner to resize it. "
                     "Try Curvature under Placement. Select Apply layout to keep your changes or Cancel to discard them.")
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
    widgets.hint(explore, "Pick a workspace background in Appearance. " + (
        "In Tracking & input, turn on Enable hand gestures and choose Calibrate pointing to try hand controls."
        if window_mode else
        "In Displays & performance, turn on Show FPS overlay to see how often each monitor updates."
    ))
    widgets.hint(explore, "Use Close workspace in the VRM tray menu, or press Ctrl+Alt+F12, to return to your physical desktop.")
