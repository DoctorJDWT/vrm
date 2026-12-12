"""Windows system colors and Tk widget styles for the workspace and layout inspector."""
import os
from pathlib import Path
from tkinter import ttk

BG, PANEL, EDGE = "#202a30", "#29343b", "#46565e"
TEXT, MUTED, ACCENT = "#edf2ef", "#acb9b6", "#98dfc5"


def high_contrast_colors():
    import ctypes
    from ctypes import wintypes

    class HighContrast(ctypes.Structure):
        _fields_ = [("size", wintypes.UINT), ("flags", wintypes.DWORD), ("scheme", wintypes.LPWSTR)]

    user32 = ctypes.windll.user32
    contrast = HighContrast(ctypes.sizeof(HighContrast))
    if not user32.SystemParametersInfoW(0x0042, contrast.size, ctypes.byref(contrast), 0) or not contrast.flags & 1:
        return None

    def color(index):
        rgb = user32.GetSysColor(index)
        return f"#{rgb & 255:02x}{(rgb >> 8) & 255:02x}{(rgb >> 16) & 255:02x}"

    return {key: color(index) for key, index in (
        ("window", 5), ("text", 8), ("control", 15), ("button_text", 18),
        ("disabled", 17), ("selected", 13), ("selected_text", 14),
    )}


def theme(root):
    colors = high_contrast_colors()
    root.configure(bg=colors["window"] if colors else BG)
    style = ttk.Style(root)
    if colors:
        style.theme_use("winnative")
        style.configure(".", font=("Segoe UI", 10), background=colors["window"], foreground=colors["text"])
        for name in ("Section.TLabel", "LayoutGroup.TLabel"):
            style.configure(name, font=("Segoe UI", 11, "bold"))
        style.configure("TButton", padding=(12, 6))
        style.configure("Apply.TButton", foreground=colors["selected_text"], background=colors["selected"])
        style.configure("Nav.TButton", anchor="w", padding=(10, 5))
        style.configure("Selected.Nav.TButton", foreground=colors["selected_text"], background=colors["selected"])
        for name in ("Add.TButton", "Remove.TButton"):
            style.configure(name, padding=(10, 4))
        root.option_add("*TCombobox*Listbox.background", colors["window"])
        root.option_add("*TCombobox*Listbox.foreground", colors["text"])
        root.option_add("*TCombobox*Listbox.selectBackground", colors["selected"])
        root.option_add("*TCombobox*Listbox.selectForeground", colors["selected_text"])
        switch_style(root, style, colors)
        return colors
    style.theme_use("clam")
    scale = float(root.tk.call("tk", "scaling")) * .75
    inset, gap = round(12 * scale), round(7 * scale)
    style.configure(".", background=BG, foreground=TEXT, font=("Segoe UI", 10))
    style.configure("TButton", foreground=TEXT, padding=(inset, gap), width=0)
    style.map("TButton", foreground=[("disabled", MUTED)])
    style.configure("Section.TLabel", font=("Segoe UI", 11, "bold"))
    style.configure("Status.TLabel", foreground=MUTED)
    style.configure("Error.TLabel", foreground="#ffd1cc")
    style.configure("Apply.TButton", foreground=BG, focuscolor=BG)
    style.configure("Add.TButton", foreground="#c6f2e1", focuscolor="#c6f2e1", padding=(10, 4))
    style.configure("Remove.TButton", foreground="#ffd1d0", focuscolor="#ffd1d0", padding=(10, 4))
    style.configure("Nav.TButton", anchor="w", padding=(inset, gap), foreground=TEXT)
    style.configure("Expand.TButton", anchor="w", padding=(inset, gap), font=("Segoe UI Semibold", 10))
    style.configure("Selected.Nav.TButton", foreground="#c6f2e1")
    for name in ("TEntry", "TSpinbox", "TCombobox"):
        style.configure(name, fieldbackground=PANEL, foreground=TEXT, insertcolor=TEXT,
                        selectbackground=ACCENT, selectforeground=BG, padding=(gap, gap))
        style.map(name, foreground=[("disabled", MUTED), ("readonly", TEXT)],
                  selectbackground=[("readonly", PANEL)], selectforeground=[("readonly", TEXT)])
    style.configure("ComboboxPopdownFrame", relief="flat", borderwidth=0, background=EDGE)
    for control in ("TCombobox", "TEntry", "TSpinbox"):
        root.option_add(f"*{control}.font", ("Segoe UI", 10))
    for option, value in dict(background=PANEL, foreground=TEXT, selectBackground=ACCENT,
                              selectForeground=BG, font=("Segoe UI", 11), relief="flat",
                              borderWidth=0, highlightThickness=round(5 * scale), highlightColor=PANEL,
                              highlightBackground=PANEL, selectBorderWidth=0).items():
        root.option_add(f"*TCombobox*Listbox.{option}", value)
    style.map("TRadiobutton", background=[("", BG)])
    style.map("Switch.TCheckbutton", background=[("", BG)])
    switch_style(root, style, colors)
    if "Glass.surface" in style.element_names():
        return

    from PIL import Image, ImageDraw, ImageTk

    images = []

    def photo(image):
        resized = image.resize((image.width // 4, image.height // 4), Image.Resampling.LANCZOS)
        images.append(ImageTk.PhotoImage(resized, master=root))
        return images[-1]

    radius = max(3, round(5 * scale))

    def surface(fill, edge=None, marker=False):
        size = radius * 16
        image = Image.new("RGBA", (size, size))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((0, 0, size - 1, size - 1), radius=radius * 4, fill=fill,
                               outline=edge, width=round(4 * scale))
        if marker:
            draw.rounded_rectangle((0, size // 4, round(12 * scale), size * 3 // 4), radius=6, fill=ACCENT)
        return photo(image)

    def chevron(up, compact=False):
        width, height = round(28 * scale), round((13 if compact else 20) * scale)
        image = Image.new("RGBA", (width * 4, height * 4))
        offset = round((7 if compact else 9) * scale) * (-1 if up else 1)
        ImageDraw.Draw(image).line([(width * 2 - abs(offset) * 2, height * 2 - offset),
                                    (width * 2, height * 2 + offset),
                                    (width * 2 + abs(offset) * 2, height * 2 - offset)],
                                   fill=TEXT, width=round(6 * scale), joint="curve")
        return photo(image)

    style.element_create("Glass.field", "image", surface(PANEL, EDGE),
                         ("disabled", surface(BG, PANEL)), ("invalid", surface(PANEL, "#ffaaa2")),
                         ("focus", surface(PANEL, ACCENT)), ("active", surface(PANEL, MUTED)),
                         border=radius + 1, padding=1, sticky="nsew")
    style.element_create("Glass.downarrow", "image", chevron(False), ("pressed", chevron(True)), sticky="")
    for direction in ("up", "down"):
        style.element_create(f"GlassSpin.{direction}arrow", "image", chevron(direction == "up", True), sticky="")
    for control in ("Entry", "Spinbox", "Combobox"):
        children = []
        if control == "Combobox":
            children.append(("Glass.downarrow", {"side": "right", "sticky": "ns"}))
        elif control == "Spinbox":
            children.append(("null", {"side": "right", "children": [
                ("GlassSpin.uparrow", {"side": "top"}), ("GlassSpin.downarrow", {"side": "bottom"})]}))
        children.append((f"{control}.padding", {"sticky": "nsew", "children": [
            (f"{control}.textarea", {"sticky": "nsew"})]}))
        style.layout(f"T{control}", [("Glass.field", {"sticky": "nsew", "children": children})])
    style.element_create("Glass.thumb", "image", surface(EDGE), ("active", surface(MUTED)),
                         width=round(8 * scale), border=radius, sticky="nswe")
    style.element_create("Glass.trough", "image", photo(Image.new("RGBA", (4, 4), BG)), sticky="nsew")
    style.layout("Vertical.TScrollbar", [("Glass.trough", {"sticky": "ns", "children": [
        ("Glass.thumb", {"sticky": "nswe"})]})])
    style.element_create("Glass.expand", "image", chevron(False), sticky="")
    style.element_create("Glass.collapse", "image", chevron(True), sticky="")
    diameter = round(18 * scale) * 4
    radio = Image.new("RGBA", (diameter + gap * 4, diameter))
    draw = ImageDraw.Draw(radio)
    circle = (0, 0, diameter - 1, diameter - 1)
    draw.ellipse(circle, fill=PANEL, outline=MUTED, width=round(5 * scale))
    unchecked = photo(radio)
    draw.ellipse(circle, fill=BG, outline=ACCENT, width=round(20 * scale))
    style.element_create("Glass.indicator", "image", unchecked, ("selected", photo(radio)), sticky="")
    style.layout("TRadiobutton", [("Radiobutton.padding", {"sticky": "nsew", "children": [
        ("Glass.indicator", {"side": "left"}),
        ("Radiobutton.focus", {"side": "left", "children": [("Radiobutton.label", {"sticky": "w"})]}),
    ]})])
    for name, element, surfaces_colors in (
        ("TButton", "Glass.surface", ("#37464e", EDGE, PANEL, PANEL)),
        ("Apply.TButton", "Glass.accent", (ACCENT, "#b5efda", "#7fcbb0", PANEL)),
        ("Add.TButton", "Glass.add", ("#2c564b", "#386c5f", "#25473e", PANEL)),
        ("Remove.TButton", "Glass.remove", ("#59383e", "#70454c", "#482f35", PANEL)),
        ("Nav.TButton", "Glass.nav", (BG, PANEL, EDGE, BG)),
        ("Selected.Nav.TButton", "Glass.nav.selected", ("#304842", "#39564e", "#25473e", PANEL)),
        ("Expand.TButton", "Glass.header", (PANEL, "#37464e", EDGE, BG)),
        ("Open.Expand.TButton", "Glass.open", ("#304842", "#39564e", EDGE, BG)),
    ):
        selected = name == "Selected.Nav.TButton"
        normal, hover, pressed, disabled = [surface(color, marker=selected) for color in surfaces_colors]
        style.element_create(element, "image", normal,
                             ("disabled", disabled), ("pressed", pressed),
                             ("focus", surface(surfaces_colors[0], TEXT, selected)), ("active", hover),
                             border=radius + 1, padding=1, sticky="nsew")
        children = []
        if name.endswith("Expand.TButton"):
            arrow = "Glass.collapse" if name.startswith("Open") else "Glass.expand"
            children.append((arrow, {"side": "right"}))
        children.append(("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": "nsew"})]}))
        style.layout(name, [(element, {"sticky": "nsew", "children": children})])
    root._root()._glass_images = images


def switch_style(root, style, colors):
    from PIL import Image, ImageDraw, ImageFont, ImageTk

    scale = float(root.tk.call("tk", "scaling")) * .75
    width, height, gap = (round(size * scale) for size in (62, 25, 9))
    element = f"Switch{width}x{height}.indicator"
    if element not in style.element_names():
        if colors:
            on, off = colors["selected"], colors["window"]
            on_text, off_text = colors["selected_text"], colors["text"]
            disabled_on, muted = off, colors["disabled"]
        else:
            on, off = ACCENT, BG
            on_text, off_text = "#162a24", TEXT
            disabled_on, muted = "#415b55", "#98a6a3"
        font = ImageFont.truetype(str(Path(os.environ["WINDIR"]) / "Fonts" / "segoeuib.ttf"), round(11 * scale * 4))
        images = []
        for enabled, selected in ((True, False), (True, True), (False, False), (False, True)):
            image = Image.new("RGBA", ((width + gap) * 4, height * 4))
            draw = ImageDraw.Draw(image)
            w, h = width * 4, height * 4
            inset = max(4, round(3 * scale * 4))
            fill = (on if enabled else disabled_on) if selected else off
            outline = fill if enabled and selected else off_text if enabled else muted
            foreground = (on_text if selected else off_text) if enabled else muted
            knob = (foreground if colors else "#ffffff") if enabled else muted
            draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=h // 2, fill=fill,
                                   outline=outline, width=max(4, round(scale * 4)))
            left = w - h + inset if selected else inset
            draw.ellipse((left, inset, left + h - 2 * inset - 1, h - inset - 1), fill=knob)
            label_x = (w - h) / 2 if selected else (w + h) / 2
            draw.text((label_x, h / 2), "ON" if selected else "OFF", font=font, fill=foreground, anchor="mm")
            images.append(ImageTk.PhotoImage(image.resize((width + gap, height), Image.Resampling.LANCZOS), master=root))
        off_image, on_image, disabled_off_image, disabled_on_image = images
        style.element_create(element, "image", off_image, ("disabled", "selected", disabled_on_image),
                             ("disabled", disabled_off_image), ("selected", on_image))
        if not hasattr(root._root(), "_switch_images"):
            root._root()._switch_images = []
        root._root()._switch_images.extend(images)
    style.configure("Switch.TCheckbutton", padding=(0, 4), focuscolor=colors["text"] if colors else TEXT)
    style.map("Switch.TCheckbutton", foreground=[("disabled", colors["disabled"] if colors else MUTED)])
    style.layout("Switch.TCheckbutton", [("Checkbutton.padding", {"sticky": "nsew", "children": [
        (element, {"side": "left"}),
        ("Checkbutton.focus", {"side": "left", "children": [("Checkbutton.label", {"sticky": "w"})]}),
    ]})])


def remove_button_style(canvas, size, colors):
    from PIL import Image, ImageDraw, ImageTk

    style = ttk.Style(canvas)
    name = f"PaneClose{size}.TButton"
    element = f"PaneClose{size}.icon"
    if element in style.element_names():
        return name

    # Draw at 4× resolution so the two diagonal strokes stay sharp at any DPI.
    extent = size * 4
    center = (extent - 1) / 2
    arm = extent * .18
    low, high = round(center - arm), round(center + arm)
    stroke = round(extent * .075)
    images = []
    states = ((BG, EDGE, TEXT), ("#743b40", "#ba7076", TEXT),
              ("#55292e", "#ba7076", TEXT), (BG, ACCENT, TEXT))
    if colors:
        normal = (colors["control"], colors["button_text"], colors["button_text"])
        active = (colors["selected"], colors["selected_text"], colors["selected_text"])
        states = (normal, active, active, active)
    for fill, border, stroke_color in states:
        image = Image.new("RGBA", (extent, extent))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((0, 0, extent - 1, extent - 1), radius=round(extent * .24),
                               fill=fill, outline=border, width=max(4, extent // 26))
        draw.line((low, low, high, high), fill=stroke_color, width=stroke)
        draw.line((low, high, high, low), fill=stroke_color, width=stroke)
        image = image.resize((size, size), Image.Resampling.BOX)
        # The overlay uses a Windows color key, so partially transparent edges would show pink.
        image.putalpha(image.getchannel("A").point(lambda alpha: 255 if alpha >= 128 else 0))
        images.append(ImageTk.PhotoImage(image, master=canvas))

    normal, hover, pressed, focused = images
    style.element_create(element, "image", normal,
                         ("pressed", pressed), ("focus", focused), ("active", hover))
    style.map(name, background=[("", canvas.cget("background"))])
    style.layout(name, [(element, {"sticky": ""})])
    root = canvas._root()
    if not hasattr(root, "_remove_images"):
        root._remove_images = []
    root._remove_images.extend(images)
    return name


