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
import settings_pages
import layout_preview
from preview import NEUTRAL


class ResponsivenessTests(unittest.TestCase):
    """Scheduling and redundant-work checks with no mapped windows or devices."""

    def test_dropdown_keeps_flat_selection_and_native_values_after_reopening_settings(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        with patch.object(workspace_styles, "high_contrast_colors", return_value=None):
            settings.theme(root)
            selector = ttk.Combobox(root, values=("Center", "Left"), state="readonly")
            selector.current(1)
            settings.theme(root)
            popup = root.tk.call("ttk::combobox::PopdownWindow", selector)
            root.tk.call("ttk::combobox::ConfigureListbox", selector)
            items = f"{popup}.f.l"
            self.assertEqual(root.tk.call(items, "get", 0, "end"), ("Center", "Left"))
            self.assertEqual(root.tk.call(items, "curselection"), (1,))
            self.assertEqual(str(root.tk.call(items, "cget", "-selectbackground")), workspace_styles.ACCENT)
            self.assertEqual(str(root.tk.call(items, "cget", "-selectborderwidth")), "0")

    def test_action_row_only_reflows_when_crossing_width_threshold(self):
        panel = SimpleNamespace(px=lambda value: value)
        widgets = settings_pages.SettingsWidgets(panel, Mock())
        row = Mock()
        buttons = [Mock(), Mock()]
        for button in buttons:
            button.winfo_reqwidth.return_value = 100
        with (patch.object(settings_pages.ttk, "Frame", return_value=row),
              patch.object(settings_pages.ttk, "Button", side_effect=buttons)):
            widgets.action_row(Mock(), [("First", Mock()), ("Second", Mock())])
        reflow = row.bind.call_args.args[1]
        for width in (300, 250, 206):
            reflow(SimpleNamespace(width=width))
        for button in buttons:
            button.grid_configure.assert_not_called()
        for width in (205, 200, 100):
            reflow(SimpleNamespace(width=width))
        for button in buttons:
            self.assertEqual(button.grid_configure.call_count, 1)
            self.assertEqual(button.grid_configure.call_args.kwargs["columnspan"], 2)
        reflow(SimpleNamespace(width=206))
        for button in buttons:
            self.assertEqual(button.grid_configure.call_count, 2)
            self.assertEqual(button.grid_configure.call_args.kwargs["columnspan"], 1)

    def test_scroll_changes_only_update_affected_geometry(self):
        panel = SimpleNamespace(body=Mock(), viewport=Mock(), scrollbar=Mock(), scroll_layout=None)
        panel.body.winfo_reqheight.return_value = 300
        panel.viewport.winfo_width.return_value = 200
        panel.viewport.winfo_height.return_value = 100
        for _ in range(10):
            Glass.update_scroll(panel)
        panel.viewport.configure.assert_called_once_with(scrollregion=(0, 0, 200, 300))
        panel.scrollbar.grid.assert_called_once_with()
        panel.viewport.winfo_height.return_value = 400
        Glass.update_scroll(panel)
        panel.scrollbar.grid_remove.assert_called_once_with()
        self.assertEqual(panel.viewport.configure.call_count, 1)
        panel.body.winfo_reqheight.return_value = 500
        Glass.update_scroll(panel)
        self.assertEqual(panel.viewport.configure.call_count, 2)
        self.assertEqual(panel.scrollbar.grid.call_count, 2)

    def test_destroy_cancels_drag_without_redrawing_destroyed_canvas(self):
        editor = SimpleNamespace(canvas=Mock(), drag_timer="timer", drag=(1, 2), guides=[1], gizmo=Mock())
        settings.LayoutEditor.cancel_drag(editor, SimpleNamespace(widget=Mock()))
        editor.canvas.after_cancel.assert_not_called()
        settings.LayoutEditor.cancel_drag(editor, SimpleNamespace(widget=editor.canvas))
        settings.LayoutEditor.cancel_drag(editor)
        editor.canvas.after_cancel.assert_called_once_with("timer")
        editor.canvas.configure.assert_not_called()
        self.assertIsNone(editor.drag)
        self.assertIsNone(editor.drag_timer)
        self.assertEqual(editor.guides, [])

    def test_destroy_cleans_up_reveal_and_escape_poll(self):
        panel = SimpleNamespace(pending_show=(1, 2, False), cancel_reveal=Mock(), set_escape_hotkey=Mock())
        Glass.dispose(panel, SimpleNamespace(widget=Mock()))
        panel.cancel_reveal.assert_not_called()
        event = SimpleNamespace(widget=panel)
        Glass.dispose(panel, event)
        self.assertIsNone(panel.pending_show)
        panel.cancel_reveal.assert_called_once_with(event)
        panel.set_escape_hotkey.assert_called_once_with(False)

    def test_preview_decodes_snapshot_after_releasing_shared_mutex(self):
        preview = layout_preview.LayoutPreview.__new__(layout_preview.LayoutPreview)
        preview.buffer = bytearray(layout_preview.HAND_OFFSET)
        preview.lock = object()
        raw = b'{"panes": {"Center": {"scale": 100}}}'
        layout_preview.struct.pack_into("<II", preview.buffer, 0, 7, len(raw))
        preview.buffer[layout_preview.DRAFT_OFFSET:layout_preview.DRAFT_OFFSET + len(raw)] = raw
        decode = json.loads
        with (patch.object(layout_preview.win32event, "WaitForSingleObject") as wait,
              patch.object(layout_preview.win32event, "ReleaseMutex") as release):
            def decode_unlocked(snapshot):
                release.assert_called_once_with(preview.lock)
                # Another writer can change the mapping without changing the snapshot.
                preview.buffer[:] = bytes(len(preview.buffer))
                return decode(snapshot)
            with patch.object(layout_preview.json, "loads", side_effect=decode_unlocked):
                self.assertEqual(preview.read(), (7, {"panes": {"Center": {"scale": 100}}}))
            wait.assert_called_once_with(preview.lock, layout_preview.win32event.INFINITE)
            release.reset_mock()
            self.assertEqual(preview.read(), (0, None))
            release.assert_called_once_with(preview.lock)


class ProfileTests(unittest.TestCase):
    def test_edid_prefers_active_image_over_inconsistent_tv_timing(self):
        from physical_display import edid_panel
        data = bytearray(128)
        data[:8] = bytes.fromhex("00 ff ff ff ff ff ff 00")
        data[21:23] = bytes([142, 80])
        data[54:56] = b"\x08\xe8"
        data[66:69] = bytes.fromhex("50 1d 74")  # A timing for an 85-inch panel.
        data[72:90] = b"\0\0\0\xfc\0SAMSUNG\n     "
        data[127] = -sum(data) % 256
        self.assertEqual(edid_panel(data), ("SAMSUNG", 1420, 800))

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

    def test_depth_edit_repairs_saved_diagonal_and_preserves_selected_inches(self):
        from preview import diagonal_unit
        editor = self.editor
        editor.data["Left"].update(frame_diagonal=.25, diagonal_inches=17.3)
        editor.select("Left")
        self.assertNotIn("scale", editor.fields)
        editor.publish()
        widths = []
        diagonal = editor.data["Left"]["frame_diagonal"]
        for depth in (-8, 0, 8):
            editor.fields["depth"][0].set(str(depth))
            editor.read_fields()
            widths.append(np.ptp(editor.quad("Left")[:, 0]))
            self.assertEqual(editor.data["Left"]["frame_diagonal"], diagonal)
        self.assertLess(widths[0], widths[1])
        self.assertLess(widths[1], widths[2])
        pane = editor.bridge.write.call_args.args[0]["panes"]["Left"]
        self.assertEqual(pane["depth"], 8)
        unit = diagonal_unit(editor.data, "Left", editor.screen_width, editor.display)
        self.assertAlmostEqual(pane["frame_diagonal"] / unit, 17.3)

    def test_select_inches_then_change_orientation_resolution_and_reload(self):
        from physical_display import PhysicalDisplay
        from preview import diagonal_inches, project, workspace_world
        e = self.editor
        e.display = PhysicalDisplay("host", "Samsung", 1420, 800, "reported")
        e.populate()
        size, combo = e.fields["diagonal_inches"]
        self.assertEqual(str(combo["state"]), "readonly")
        self.assertIn("32", combo["values"])
        size.set("32")
        e.field_change(SimpleNamespace(widget=combo))
        self.assertAlmostEqual(float(size.get()), 32, places=1)
        e.select("Left")
        size.set("27")
        e.field_change(SimpleNamespace(widget=combo))
        e.modes["Left"][2560, 1440] = (60, 120)
        for key, value in (("resolution", "2560 x 1440"), ("orientation", "Portrait")):
            var, field = e.fields[key]
            var.set(value)
            e.field_change(SimpleNamespace(widget=field))
        self.assertAlmostEqual(float(size.get()), 27, places=1)
        e.submit()
        saved = settings.layout_snapshot(e.apply.call_args.args[0], e.modes)
        world = workspace_world(saved, .70, NEUTRAL)
        for role, expected in (("Center", 32), ("Left", 27)):
            q = project(world[role], .70)
            self.assertAlmostEqual(diagonal_inches(q, e.display, (1280, 720)), expected, places=1)
        self.assertEqual(saved["Left"]["diagonal_inches"], 27)
        e.data["Left"].update(x=20, yaw=29, pitch=-11)
        e.publish()
        e.update_diagonal(force=True)
        self.assertEqual(size.get(), "27")
        self.assertEqual(saved["Left"]["width"], 2560)
        self.assertGreater(np.ptp(world["Left"][:, 1]), np.ptp(world["Left"][:, 0]))

    def test_gizmo_arrows_tap_hold_drag_and_rings(self):
        e = self.editor
        e.draw()
        g = e.gizmo
        def press(field, vector=(0, 0), sign=1):
            key = (field, 0) if field == "depth" else (field, sign)
            origin = g.positions.get(key, g.center)
            radius = g.button_radius if key in g.positions else g.radius
            x, y = np.array(origin) + radius * np.array(vector)
            self.assertEqual(g.hit(x, y), (field, sign))
            e.press(SimpleNamespace(x=x, y=y))
            self.assertIsNotNone(g.gesture)
            return x, y

        x, y = press("x")
        e.end_move(x, y)
        e.finish_drag()
        self.assertAlmostEqual(e.data["Center"]["x"], 100/1920)
        x, y = press("y")
        g.next_repeat = 0
        e.move_to(x, y)
        held = e.data["Center"]["y"]
        self.assertLess(held, -100/1080)
        e.end_move(x, y)
        e.finish_drag()
        self.assertEqual(held, e.data["Center"]["y"])
        x, y = press("depth", (-.5, .5))
        e.end_move(x-40, y+40)
        e.finish_drag()
        self.assertGreater(e.data["Center"]["depth"], 0)
        x, y = press("pan")
        start = dict(e.data["Center"])
        e.end_move(x+38, y+24)
        e.finish_drag()
        self.assertAlmostEqual(e.data["Center"]["x"], start["x"]+3800/1920)
        self.assertAlmostEqual(e.data["Center"]["y"], start["y"]+2400/1080)
        for field, angle in (("pitch", np.pi/2), ("yaw", 0), ("roll", np.pi/4)):
            rx, ry = g.rotations[field][0]
            center = np.array(g.center)
            radius = g.radius
            u, v = g.frames[field]
            basis = np.array([[u, -v], [v, u]])
            press(field, basis @ (rx*np.cos(angle), ry*np.sin(angle)))
            end = center + radius * (basis @ (rx*np.cos(angle+.25), ry*np.sin(angle+.25)))
            e.end_move(*end)
            e.finish_drag()
            self.assertAlmostEqual(e.data["Center"][field], np.rad2deg(.25), places=5)

    def test_position_fields_share_screen_origin_across_monitor_slots(self):
        e = self.editor
        for role in ("Left", "Monitor 4"):
            e.select(role)
            var, widget = e.fields["y"]
            var.set("9")
            e.field_change(SimpleNamespace(widget=widget))
            self.assertAlmostEqual(e.gizmo.center[1], .59*1080, places=3)
            self.assertAlmostEqual(float(var.get()), 9, places=3)
        self.assertNotEqual(e.data["Left"]["y"], e.data["Monitor 4"]["y"])
        e.select("Left")
        self.assertAlmostEqual(float(e.fields["y"][0].get()), 9, places=3)

    def test_rings_follow_rolled_curved_surface_and_accept_hits_on_the_drawn_line(self):
        e = self.editor
        e.data["Center"].update(roll=37, pitch=22, yaw=28, curvature=55)
        e.publish()
        e.draw()
        g = e.gizmo
        from preview import surface_columns
        columns = surface_columns(e.outline("Center"))
        mid = len(columns)//2
        across = columns[mid+1].mean(axis=0)-columns[mid-1].mean(axis=0)
        down = columns[mid, 1]-columns[mid, 0]
        for field, direction, index in (("yaw", across, 0), ("pitch", down, 16)):
            line = np.array(e.canvas.coords(g.rings[field][-1])).reshape(-1, 2)
            vector = line[index]-g.center
            self.assertGreater(np.dot(vector, direction)/(np.linalg.norm(vector)*np.linalg.norm(direction)), .995)
            self.assertEqual(g.hit(*line[index]), (field, 1))

    def test_gizmo_targets_remain_separate_near_output_edges(self):
        g = self.editor.gizmo
        for center in ((35, 35), (600, 400), (1165, 765)):
            x, y = center
            g.draw(center, (x-20, y-20, x+20, y+20), (0, 0, 1200, 800))
            self.assertEqual(g.hit(*g.center), ("pan", 1))
            for target, point in g.positions.items():
                self.assertEqual(g.hit(*point)[0], target[0])
                self.assertGreaterEqual(point[0], g.button_radius)
                self.assertLessEqual(point[0], 1200-g.button_radius)
                self.assertGreaterEqual(point[1], g.button_radius)
                self.assertLessEqual(point[1], 800-g.button_radius)
                for other, other_point in g.positions.items():
                    if target != other:
                        self.assertGreaterEqual(np.linalg.norm(np.array(point)-other_point), 2*g.button_radius)

    def test_copy_and_smart_align_keep_size_and_respect_rough_side(self):
        from preview import smart_align
        e = self.editor
        e.modes = {r: e.modes[r] for r in ("Center", "Right")}
        e.data["Center"].update(curvature=10, refresh_hz=60)
        source = dict(e.data["Center"])
        copy = settings.duplicate_pane({"Center": source}, "Center", "Right", .70, NEUTRAL)
        self.assertEqual(copy["frame_basis"], "Center")
        self.assertEqual((copy["scale"], copy["width"], copy["curvature"], copy["refresh_hz"]), (100, 1920, 10, 60))
        self.assertIsNone(copy["desktop_x"])
        self.assertEqual(source, e.data["Center"])
        copy.update(x=19, y=1)
        pair = {"Center": source, "Right": copy}
        result = smart_align(pair, .70, NEUTRAL)
        for role, (x, y) in result.items():
            e.data[role] = dict(pair[role], x=x, y=y)
        e.publish()
        center, right = e.geometry("Center"), e.geometry("Right")
        self.assertGreater(right[0], center[2])
        self.assertLess(right[0]-center[2], 8)
        self.assertEqual(result, smart_align({r: e.data[r] for r in pair}, .70, NEUTRAL))

    def test_capture_saves_current_camera_aim_for_all_monitors(self):
        from preview import workspace_world
        editor = self.editor
        eye = np.array([.12, -.04, .74])
        editor.select("Left")
        editor.bridge.capture_eye.return_value = eye
        editor.set_static(True)
        self.assertNotIn("static_eye", self.panes["Center"])
        with TemporaryDirectory() as directory:
            path = Path(directory) / "monitors.json"
            settings.save(editor.data, destination=path)
            saved = settings.load(path)
            layout = settings.layout_snapshot(saved, saved)
            restored = settings.restore_layout(self.panes, layout)
        expected = workspace_world(self.panes, .70, eye)
        held = workspace_world(restored, .70, NEUTRAL)
        for role in expected:
            np.testing.assert_array_equal(held[role], expected[role])
        editor.bridge.capture_eye.return_value = None
        editor.set_static(True)
        self.assertEqual(editor.data["Center"]["static_eye"], eye.tolist())
        editor.set_static(False)
        self.assertNotIn("static_eye", editor.data["Center"])

        editor.bridge.capture_eye.return_value = eye
        editor.set_static(True)
        editor.submit()
        self.apply.assert_called_once_with(editor.data)

    def test_expanded_sections_do_not_overlap_each_other_or_their_headers(self):
        editor = self.editor
        for name in editor.sections:
            editor.toggle_section(name)
        rows = [widget.grid_info()["row"] for widget in (*editor.sections.values(), *editor.headers.values())]
        self.assertEqual(len(set(rows)), len(rows))
        self.assertIs(editor.error.master, editor.glass.footer)

    def test_pose_controls_share_one_page_and_reset_only_the_selected_pose(self):
        editor = self.editor
        self.assertEqual(len({editor.fields[key][1].master for key in
                              ("x", "y", "depth", "yaw", "pitch", "roll")}), 1)
        editor.fields["yaw"][0].set("23")
        editor.fields["curvature"][0].set("12")
        editor.field_change()
        editor.reset_pose()
        self.assertEqual(editor.data["Center"]["yaw"], 0)
        self.assertEqual(editor.data["Center"]["curvature"], 12)
        self.apply.assert_not_called()

    def test_map_selection_drag_and_identify_are_draft_only(self):
        editor = self.editor
        editor.identify()
        self.assertEqual(len(editor.canvas.find_withtag("identity")), 2 * len(editor.modes))
        editor.hide_numbers()
        self.assertFalse(editor.canvas.find_withtag("identity"))
        editor.start_map_drag("Left", SimpleNamespace(x=1, y=1))
        self.assertEqual(editor.selected.get(), "Left")
        before = editor.data["Left"]["x"]
        with patch.object(editor.map, "winfo_width", return_value=400):
            editor.move_on_map(SimpleNamespace(x=21, y=1))
        editor.finish_drag()
        self.assertGreater(editor.data["Left"]["x"], before)
        self.apply.assert_not_called()

    def test_invalid_depth_is_recoverable_across_sections_and_monitor_selection(self):
        e = self.editor
        e.fields["depth"][0].set("")
        e.toggle_section("Display mode")
        e.submit()
        self.apply.assert_not_called()
        self.assertIn("Depth", e.error.cget("text"))
        self.assertIn("Precise placement", e.expanded)
        self.assertTrue(e.fields["depth"][1].instate(["invalid"]))
        self.assertFalse(e.select("Right"))
        self.assertEqual(e.selected.get(), "Center")
        e.fields["depth"][0].set("12,5 cm")
        e.fields["yaw"][0].set("12\N{DEGREE SIGN}")
        self.assertTrue(e.select("Right"))
        self.assertEqual(e.data["Center"]["depth"], 12.5)
        self.assertEqual(e.data["Center"]["yaw"], 12)
        e.fields["desktop_x"][0].set("3.5")
        e.submit()
        self.apply.assert_not_called()
        self.assertIn("Windows desktop position", e.expanded)
        e.fields["desktop_x"][0].set("")
        e.submit()
        self.apply.assert_called_once_with(e.data)
        self.assertIsNone(e.data["Right"]["desktop_x"])
        self.assertEqual(self.panes["Center"]["scale"], 100)

    def test_repeated_press_replaces_timer_and_destroy_cancels_it(self):
        e = self.editor
        point = e.quad("Center").mean(axis=0)
        event = SimpleNamespace(x=point[0], y=point[1])
        e.press(event)
        first_timer = e.drag_timer
        self.assertIsNotNone(first_timer)
        e.press(event)
        second_timer = e.drag_timer
        timers = self.root.tk.call("after", "info")
        self.assertNotIn(first_timer, timers)
        self.assertIn(second_timer, timers)
        self.dialog.destroy()
        self.assertNotIn(second_timer, self.root.tk.call("after", "info"))
        self.assertIsNone(e.drag_timer)

    def test_fit_sets_screen_diagonal(self):
        e = self.editor
        e.best_size()
        self.assertEqual(e.fields["diagonal_inches"][0].get(), f"{e.data['Center']['diagonal_inches']:g}")
        self.assertEqual(e.data["Center"]["scale"], 100)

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

    def test_display_aspect_ratio_filters_modes_and_refresh_rates(self):
        e = self.editor
        e.modes["Center"].update({(3440, 1440): (60,), (5120, 2160): (60,),
                                  (5120, 1440): (60, 120), (7680, 2160): (60,)})
        e.data["Center"].update(width=3440, height=1440, refresh_hz=60)
        e.populate()
        ratio, ratio_field = e.fields["resolution_ratio"]
        resolution, resolution_field = e.fields["resolution"]
        refresh, refresh_field = e.fields["refresh_hz"]
        self.assertEqual(ratio.get(), "21:9")
        self.assertEqual(resolution_field["values"], ("3440 x 1440", "5120 x 2160"))

        ratio.set("32:9")
        e.field_change(SimpleNamespace(widget=ratio_field))
        self.assertEqual(resolution.get(), "5120 x 1440")
        self.assertEqual(resolution_field["values"], ("5120 x 1440", "7680 x 2160"))
        self.assertEqual(refresh_field["values"], ("Automatic", "60 Hz", "120 Hz"))
        refresh.set("120 Hz")
        resolution.set("7680 x 2160")
        e.field_change(SimpleNamespace(widget=resolution_field))
        self.assertEqual(refresh.get(), "Automatic")
        self.assertEqual(settings.aspects(e.data["Center"]), (32 / 9, 32 / 9))

        self.assertTrue(e.select("Left"))
        self.assertEqual(ratio_field["values"], ("16:9",))
        self.assertEqual(resolution_field["values"], ("1920 x 1080",))
        self.assertTrue(e.select("Center"))
        self.assertEqual(resolution.get(), "7680 x 2160")

    def test_corner_drag_moves_selected_overlapping_monitor_without_resizing(self):
        e = self.editor
        role = "Monitor 4"
        e.select(role)
        e.data[role].update(y=31, roll=12, curvature=50)
        e.populate()
        e.publish()
        before = e.quad(role).copy()
        size = e.data[role]["scale"]
        pointer = before[2] + .02 * (before.mean(axis=0)-before[2])
        e.press(SimpleNamespace(x=pointer[0], y=pointer[1]))
        e.move_to(*(pointer + .25 * (pointer-before[0])))
        e.finish_drag()
        self.assertEqual(e.role, role)
        self.assertEqual(e.data[role]["scale"], size)
        self.assertFalse(np.allclose(e.quad(role), before))
        self.assertFalse(hasattr(e, "handles"))
        center = e.quad(role).mean(axis=0)
        e.press(SimpleNamespace(x=center[0], y=center[1]))
        self.assertEqual(e.role, role)
        start = e.data[role]["x"]
        e.move_to(center[0]+96, center[1])
        e.finish_drag()
        self.assertAlmostEqual(e.data[role]["x"]-start, 5)

    def test_hinged_portrait_side_resizes_only_from_menu(self):
        e = self.editor
        e.data["Center"].update(hinged_sides=True, curvature=30)
        e.data["Left"].update(orientation=1, curvature=40)
        e.publish()
        e.select("Left")
        before = e.quad("Left").copy()
        middle = before.mean(axis=0)
        e.press(SimpleNamespace(x=middle[0], y=middle[1]))
        self.assertIsNone(e.drag)
        scale = e.data["Left"]["scale"]
        pointer = before[0] + .02 * (middle-before[0])
        e.press(SimpleNamespace(x=pointer[0], y=pointer[1]))
        e.move_to(*(pointer + .3 * (pointer-before[2])))
        e.finish_drag()
        self.assertEqual(e.data["Left"]["scale"], scale)
        self.assertEqual(e.role, "Left")
        size, combo = e.fields["diagonal_inches"]
        size.set(str(float(size.get()) * 1.2))
        e.field_change(SimpleNamespace(widget=combo))
        self.assertGreater(e.data["Left"]["frame_diagonal"], 0)
        self.assertGreater(np.ptp(e.quad("Left")[:, 1]), np.ptp(before[:, 1]))
        np.testing.assert_allclose(e.quad("Left")[[1, 2]].mean(axis=0),
                                   before[[1, 2]].mean(axis=0), atol=.5)

    def test_dragged_outline_matches_projector_vertices_with_manual_eye(self):
        from preview import FLAT_STRIP, pose_vertices, workspace_world
        editor = self.editor
        role = "Monitor 4"
        editor.data["Center"].update(static_eye=[.14, -.04, .78], manual_eye=True)
        editor.publish()
        editor.outline(role)
        editor.data[role].update(depth=8, yaw=15, pitch=-20)
        editor.publish(moved_role=role)
        panes = editor.bridge.write.call_args.args[0]["panes"]
        world = workspace_world(panes, editor.screen_width, editor.eye)[role]
        vertices = pose_vertices(world, editor.screen_width, 1)[:4]
        pixels = (vertices[:, :2] / vertices[:, 3:4] * [1, -1] + 1) * [960, 540]
        np.testing.assert_allclose(editor.outline(role)[FLAT_STRIP], pixels, atol=.001)
        np.testing.assert_allclose(editor.outline(role, panes[role])[FLAT_STRIP], pixels, atol=.001)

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
    def test_panel_size_is_stable_and_bounded_by_output(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        settings.theme(root)
        panel = Glass(root, "Settings", root.withdraw, lambda *_: None)
        panel.output_area = (0, 0, 1920, panel.px(700))
        with patch.object(settings, "load_preference", return_value=[]):
            panel.use_panel_size()
        self.assertEqual(panel.width, panel.px(460))
        for size, height in (([453, 538], 538), ([605, 790], 700)):
            with patch.object(settings, "load_preference", return_value=size):
                panel.use_panel_size()
            for content in (50, 1800):
                panel.body.configure(height=panel.px(content))
                root.update_idletasks()
                self.assertEqual(panel.size_content(panel.width), panel.px(height))

    def test_drag_all_borders_and_restore_dimensions(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        settings.theme(root)
        moved = Mock()
        panel = Glass(root, "Settings", root.withdraw, moved)
        ttk.Button(panel.footer, text="Close").grid()
        area = (-9000, -9000, -5000, -5000)
        with TemporaryDirectory() as folder, patch.object(settings, "PATH", Path(folder) / "monitors.json"), \
             patch.object(root, "focus_force"), patch.object(win32gui, "SetForegroundWindow"):
            panel.use_panel_size()
            panel.show(-8000, -8000, area, 0)
            root.update()
            for edge in ("n", "s", "e", "w", "nw", "ne", "sw", "se"):
                with self.subTest(edge=edge):
                    left, top, right, bottom = win32gui.GetWindowRect(panel._window_handle())
                    width, height = panel.size
                    horizontal = 4 if "w" in edge else width - 4 if "e" in edge else width // 2
                    vertical = 4 if "n" in edge else height - 4 if "s" in edge else height // 2
                    start = dict(x=horizontal, y=vertical, rootx=left + horizontal, rooty=top + vertical)
                    panel.event_generate("<Motion>", **start)
                    self.assertTrue(panel.cget("cursor"))
                    panel.event_generate("<ButtonPress-1>", **start)
                    start["rootx"] += -17 if "w" in edge else 17
                    start["rooty"] += -23 if "n" in edge else 23
                    panel.event_generate("<B1-Motion>", **start)
                    root.update()
                    panel.event_generate("<ButtonRelease-1>", **start)
                    root.update()
                    self.assertEqual(win32gui.GetWindowRect(panel._window_handle()),
                                     (left - 17 * ("w" in edge), top - 23 * ("n" in edge),
                                      right + 17 * ("e" in edge), bottom + 23 * ("s" in edge)))
                    self.assertEqual(panel.winfo_width(), panel.size[0])
                    self.assertEqual(panel.footer.winfo_width(), panel.size[0] - 2 * panel.pad)
            self.assertEqual(moved.call_count, 5)
            panel.use_panel_size()
            for saved, actual in zip((panel.width, panel.panel_height), panel.size):
                self.assertAlmostEqual(saved, actual, delta=max(1, panel.scale))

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
        test.assertFalse(e.fields["depth"][1].winfo_ismapped())
        e.headers["Precise placement"].invoke()
        root.update()
        size = e.fields["depth"][1]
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
        for value in ("", "12"):
            e.fields["depth"][0].set(value)
            apply.focus_force()
            root.update()
            apply.event_generate("<KeyPress-space>")
            if apply.winfo_exists():
                apply.event_generate("<KeyRelease-space>")
            root.update()
            if not value:
                test.apply.assert_not_called()
                test.assertIs(root.focus_get(), size)
                test.assertIn("Depth", e.error.cget("text"))
        test.apply.assert_called_once_with(e.data)
        test.assertEqual(e.data["Center"]["depth"], 12)
    finally:
        test.doCleanups()


if __name__ == "__main__" and sys.argv[1:] == ["--keyboard-check"]:
    keyboard_check()
