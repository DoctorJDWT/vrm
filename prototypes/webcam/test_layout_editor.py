"""Exercise the placement inspector through Tk without changing the Windows desktop."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import ttk
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import win32gui

from glass_panel import Glass
import monitor_settings as settings
import workspace_styles
from preview import NEUTRAL


class ProfileTests(unittest.TestCase):
    def test_locked_preference_retries_then_preserves_original_on_failure(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "preference.json"
            settings.save("monitor", destination=path)
            with path.open(encoding="utf-8") as reader:
                with patch.object(settings.time, "sleep", side_effect=lambda _: reader.close()) as pause:
                    settings.save("window", destination=path)
                self.assertGreaterEqual(pause.call_count, 1)
            with path.open(encoding="utf-8"), patch.object(settings.time, "sleep"):
                with self.assertRaises(PermissionError):
                    settings.save("hybrid", destination=path)
            self.assertEqual(settings.load_preference(path, ""), "window")
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_json_orientation_type_is_validated_before_opening_inspector(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "monitors.json"
            for invalid in (1.0, True, "1", 4):
                with self.subTest(orientation=repr(invalid)):
                    path.write_text(json.dumps({"Center": {"orientation": invalid}}))
                    with self.assertRaisesRegex(ValueError, "orientation"):
                        settings.load(path)
            for orientation in range(len(settings.ORIENTATIONS)):
                path.write_text(json.dumps({"Center": {"orientation": orientation}}))
                self.assertEqual(settings.load(path)["Center"]["orientation"], orientation)


class ContrastInspectorTests(unittest.TestCase):
    def test_keyboard_traversal_validation_and_submit_on_private_desktop(self):
        result = subprocess.run([sys.executable, "-B", __file__, "--keyboard-check"],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_removable_zones_use_system_palette_and_named_remove_action(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        colors = dict(window="#000000", text="#ffffff", control="#000000", button_text="#ffff00",
                      disabled="#808080", selected="#00ffff", selected_text="#000000")
        bridge = Mock()
        bridge.eye.return_value = NEUTRAL
        remove = Mock()
        with patch.object(workspace_styles, "high_contrast_colors", return_value=colors):
            for window_zones in (False, True):
                with self.subTest(window_zones=window_zones):
                    dialog = tk.Toplevel(root)
                    dialog.withdraw()
                    panes = settings.defaults()
                    modes = {role: {(1920, 1080): (60,)} for role in panes}
                    editor = settings.LayoutEditor(dialog, panes, modes, Mock(), .7, bridge, Mock(),
                                                   remove_monitor=remove, window_zones=window_zones)
                    editor.viewport = lambda: (0, 0, 1280, 720)
                    editor.draw()
                    self.assertEqual(ttk.Style(root).theme_use(), "winnative")
                    self.assertEqual(editor.canvas.itemcget(editor.outlines["Center"], "outline"), colors["selected"])
                    self.assertEqual(editor.canvas.itemcget(editor.outlines["Right"], "outline"), colors["text"])
                    window = editor.canvas.itemcget(editor.close_buttons["Right"], "window")
                    button = editor.canvas.nametowidget(window)
                    self.assertEqual(button.cget("text"), "Remove Right")
                    button.invoke()
                    remove.assert_called_with(editor.glass, "Right")
                    dialog.destroy()


class LayoutEditorTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.dialog = tk.Toplevel(self.root)
        self.dialog.withdraw()
        self.panes = settings.defaults(settings.ALL_ROLES)
        self.apply = Mock()
        bridge = Mock()
        bridge.eye.return_value = NEUTRAL
        modes = {role: {(1920, 1080): (60,)} for role in self.panes}
        self.editor = settings.LayoutEditor(self.dialog, self.panes, modes, self.apply,
                                           .70, bridge, lambda *_: None)
        self.editor.viewport = lambda: (0, 0, 1920, 1080)
        self.editor.snap.set(False)

    def test_invalid_size_is_recoverable_across_tabs_and_monitor_selection(self):
        e = self.editor
        e.fields["scale"][0].set("")
        e.notebook.select(2)
        e.submit()
        self.apply.assert_not_called()
        self.assertIn("Size", e.error.cget("text"))
        self.assertEqual(e.notebook.index("current"), 0)
        self.assertFalse(e.select("Right"))
        self.assertEqual(e.selected.get(), "Center")
        e.fields["scale"][0].set("112,5 %")
        e.fields["yaw"][0].set("12\N{DEGREE SIGN}")
        self.assertTrue(e.select("Right"))
        self.assertEqual(e.data["Center"]["scale"], 112.5)
        self.assertEqual(e.data["Center"]["yaw"], 12)
        e.fields["desktop_x"][0].set("3.5")
        e.submit()
        self.apply.assert_not_called()
        self.assertEqual(e.notebook.index("current"), 2)
        e.fields["desktop_x"][0].set("")
        e.submit()
        self.apply.assert_called_once_with(e.data)
        self.assertIsNone(e.data["Right"]["desktop_x"])
        self.assertEqual(self.panes["Center"]["scale"], 100)

    def test_fit_can_replace_an_unfinished_size(self):
        e = self.editor
        e.fields["scale"][0].set("-")
        e.best_size()
        self.assertEqual(float(e.fields["scale"][0].get()), e.data["Center"]["scale"])
        self.assertGreater(e.data["Center"]["scale"], settings.MIN_SCALE)

    def test_square_resolution_hides_orientation_and_uses_unrotated_desktop(self):
        e = self.editor
        e.modes["Center"][1080, 1080] = (60,)
        orientation, field = e.fields["orientation"]
        orientation.set("Portrait")
        e.read_fields()
        resolution, resolution_field = e.fields["resolution"]

        resolution.set("1080 x 1080")
        e.field_change(SimpleNamespace(widget=resolution_field))
        self.assertFalse(field.grid_info())
        self.assertFalse(e.orientation_label.grid_info())
        self.assertEqual(settings.desktop_orientation(e.data["Center"]), 0)

        resolution.set("1920 x 1080")
        e.field_change(SimpleNamespace(widget=resolution_field))
        self.assertTrue(field.grid_info())
        self.assertTrue(e.orientation_label.grid_info())
        self.assertEqual(orientation.get(), "Portrait")
        self.assertEqual(settings.desktop_orientation(e.data["Center"]), 1)

    def test_resize_keeps_opposite_corner_and_moves_selected_overlapping_monitor(self):
        e = self.editor
        role = "Monitor 4"
        e.select(role)
        e.data[role].update(y=31, roll=12, curvature=50)
        e.populate()
        e.publish()
        before = e.quad(role).copy()
        pointer = before[2]
        e.press(SimpleNamespace(x=pointer[0], y=pointer[1]))
        e.move_to(*(pointer + .25 * (pointer-before[0])))
        e.finish_drag()
        np.testing.assert_allclose(e.quad(role)[0], before[0], atol=.5)
        self.assertGreater(e.data[role]["scale"], 115)
        center = e.quad(role).mean(axis=0)
        e.press(SimpleNamespace(x=center[0], y=center[1]))
        self.assertEqual(e.role, role)
        start = e.data[role]["x"]
        e.move_to(center[0]+96, center[1])
        e.finish_drag()
        self.assertAlmostEqual(e.data[role]["x"]-start, 5)

    def test_hinged_portrait_side_resizes_at_the_seam(self):
        e = self.editor
        e.data["Center"].update(hinged_sides=True, curvature=30)
        e.data["Left"].update(orientation=1, curvature=40)
        e.publish()
        e.select("Left")
        before = e.quad("Left").copy()
        middle = before.mean(axis=0)
        e.press(SimpleNamespace(x=middle[0], y=middle[1]))
        self.assertIsNone(e.drag)
        pointer = before[0]
        e.press(SimpleNamespace(x=pointer[0], y=pointer[1]))
        e.move_to(*(pointer + .3 * (pointer-before[2])))
        e.finish_drag()
        self.assertGreater(e.data["Left"]["scale"], 100)
        np.testing.assert_allclose(e.quad("Left")[[1, 2]].mean(axis=0),
                                   before[[1, 2]].mean(axis=0), atol=.5)

    def test_drag_refreshes_hinged_group_and_preserves_independent_outlines(self):
        e = self.editor
        e.data["Center"].update(hinged_sides=True, curvature=30)
        e.publish()
        before = {role: e.outline(role) for role in e.modes}
        e.data["Center"]["x"] += 5
        e.publish(moved_role="Center")
        moved = {role: e.outline(role) for role in e.modes}
        self.assertIs(before["Monitor 4"], moved["Monitor 4"])
        for role in ("Center", "Left", "Right"):
            self.assertFalse(np.array_equal(before[role], moved[role]))
        e.publish()
        for role in e.modes:
            np.testing.assert_array_equal(moved[role], e.outline(role))


class GlassRevealTests(unittest.TestCase):
    def test_first_reveal_has_the_final_scroll_layout(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        settings.theme(root)
        panel = Glass(root, "Workspace settings", root.withdraw, lambda *_: None)
        for text in ("Recenter", "Edit monitor layout", "Hide monitors", "Wallpaper Engine"):
            ttk.Button(panel.body, text=text).grid(sticky="ew")
        ttk.Button(panel.footer, text="Close workspace").grid()
        selector = ttk.Combobox(panel.scroll_area, values=("Workspace", "Appearance"), state="readonly")
        area = (-9000, -9000, -9000 + panel.px(300), -9000 + panel.px(205))
        attributes = root.attributes
        finished = tk.BooleanVar(root)
        reveals = []

        def observe_alpha(*args):
            if args == ("-alpha", panel.opacity):
                hwnd = panel._window_handle()
                reveals.append((win32gui.GetLayeredWindowAttributes(hwnd)[1],
                                win32gui.GetWindowRect(hwnd), panel.viewport.winfo_height(),
                                selector.winfo_height() if selector.winfo_ismapped() else 0,
                                panel.scrollbar.winfo_ismapped(), panel.material))
                finished.set(True)
            return attributes(*args)

        with (patch.object(root, "attributes", side_effect=observe_alpha),
              patch.object(root, "focus_force"), patch.object(win32gui, "SetForegroundWindow")):
            for compact in (False, True):
                if compact:
                    selector.grid(row=0, column=0, columnspan=3, sticky="ew")
                finished.set(False)
                panel.show(*area[:2], area, 0)
                timeout = root.after(2000, lambda: finished.set(True))
                root.wait_variable(finished)
                root.after_cancel(timeout)
                root.withdraw()

        self.assertEqual(len(reveals), 2)
        for alpha, rect, viewport_height, navigation_height, scrollbar_visible, _ in reveals:
            self.assertEqual(alpha, 0)
            self.assertEqual(rect, area)
            self.assertEqual(viewport_height + navigation_height, int(panel.itemcget(panel.scroll_item, "height")))
            self.assertTrue(scrollbar_visible)
        self.assertGreater(reveals[1][3], 0)
        self.assertIs(reveals[0][-1], reveals[1][-1])


def keyboard_check():
    import win32con
    import win32service

    # Exercise native focus without transferring it away from the user's desktop.
    desktop = win32service.CreateDesktop(f"VRM-Inspector-{os.getpid()}", 0, win32con.GENERIC_ALL, None)
    desktop.SetThreadDesktop()
    test = LayoutEditorTests()
    try:
        test.setUp()
        e, root = test.editor, test.root
        e.inspector.deiconify()
        root.update()
        size = e.fields["scale"][1]
        size.focus_force()
        root.update()
        expected = size.tk_focusNext()
        size.event_generate("<Tab>")
        root.update()
        test.assertIs(root.focus_get(), expected)
        expected.event_generate("<Shift-Tab>")
        root.update()
        test.assertIs(root.focus_get(), size)

        apply = next(widget for widget in e.glass.footer.winfo_children()
                     if widget.cget("text") == "Apply layout")
        for value in ("", "125"):
            e.fields["scale"][0].set(value)
            apply.focus_force()
            root.update()
            apply.event_generate("<KeyPress-space>")
            if apply.winfo_exists():
                apply.event_generate("<KeyRelease-space>")
            root.update()
            if not value:
                test.apply.assert_not_called()
                test.assertIs(root.focus_get(), size)
                test.assertIn("Size", e.error.cget("text"))
        test.apply.assert_called_once_with(e.data)
        test.assertEqual(e.data["Center"]["scale"], 125)
    finally:
        test.doCleanups()


if __name__ == "__main__" and sys.argv[1:] == ["--keyboard-check"]:
    keyboard_check()
