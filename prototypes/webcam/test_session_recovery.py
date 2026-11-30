from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from tkinter import ttk

import desktop_session as session
from glass_panel import Glass
import monitor_settings as settings


class SessionRecovery(unittest.TestCase):
    def test_partial_control_setup_releases_open_handles_and_root(self):
        root, first_event = Mock(), Mock()
        with (patch.object(session.tk, "Tk", return_value=root),
              patch.object(session.win32event, "CreateEvent",
                           side_effect=[first_event, OSError("event unavailable")])):
            with self.assertRaisesRegex(OSError, "event unavailable"):
                session.run_preview({"Center": "DISPLAY1"}, "physical",
                                    settings=settings.defaults(("Center",)))
        first_event.Close.assert_called_once_with()
        root.destroy.assert_called_once_with()

    def test_tracker_start_cleanup_survives_projector_launch_failure(self):
        tracker = Mock()
        tracker.poll.return_value = None
        tracker.stdout.closed = False
        tracker.wait.side_effect = [session.subprocess.TimeoutExpired("tracker", 5), 0]
        with TemporaryDirectory() as folder, ExitStack() as mocks:
            mocks.enter_context(patch.object(settings, "PATH", Path(folder) / "monitors.json"))
            mocks.enter_context(patch.object(session.subprocess, "Popen",
                                             side_effect=[tracker, OSError("projector unavailable")]))
            with self.assertRaisesRegex(OSError, "projector unavailable"):
                session.run_preview({"Center": "DISPLAY1"}, "physical",
                                    settings=settings.defaults(("Center",)))
        tracker.stdout.close.assert_called_once_with()
        tracker.terminate.assert_called_once_with()
        tracker.kill.assert_called_once_with()

    def test_tutorial_opens_once_after_projector_is_ready(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "monitors.json"
            shown = path.with_name("quick-tutorial-shown.json")
            section = path.with_name("settings-section.json")

            for first_start in (True, False):
                with self.subTest(first_start=first_start), ExitStack() as mocks:
                    root = session.tk.Tk()
                    child = Mock(pid=1)
                    child.poll.return_value = None
                    child.wait.return_value = 0
                    mocks.enter_context(patch.object(settings, "PATH", path))
                    mocks.enter_context(patch.object(session.tk, "Tk", return_value=root))
                    mocks.enter_context(patch.object(session.gui, "FindWindow", return_value=1))
                    mocks.enter_context(patch.object(session.win32process, "GetWindowThreadProcessId",
                                                     return_value=(0, child.pid)))
                    mocks.enter_context(patch.object(session.subprocess, "Popen", side_effect=[Mock(), child]))
                    mocks.enter_context(patch.object(session, "displays", return_value={
                        "physical": {"Monitor": (0, 0, 1920, 1080)},
                    }))
                    show = mocks.enter_context(patch.object(Glass, "show"))
                    mocks.enter_context(patch.object(Glass, "set_escape_hotkey"))
                    set_reply = mocks.enter_context(patch.object(session.gui, "PostMessage"))
                    user = mocks.enter_context(patch.object(session, "USER"))
                    user.GetPropW.side_effect = lambda *_: set_reply.call_args.args[3] * 2 + 1
                    events = mocks.enter_context(patch.object(session.win32event, "CreateEvent",
                                                              wraps=session.win32event.CreateEvent))
                    after = mocks.enter_context(patch.object(root, "after"))
                    mocks.enter_context(patch.object(root, "wait_variable",
                                                     side_effect=lambda _: after.call_args.args[1]()))

                    def interact():
                        poll = next(call.args[1] for call in after.call_args_list if call.args[0] == 200)
                        show.assert_not_called()
                        self.assertEqual(shown.exists(), not first_start)
                        ready_name = next(call.args[3] for call in events.call_args_list
                                          if call.args[3].endswith("-ready"))
                        ready = session.win32event.OpenEvent(session.con.EVENT_MODIFY_STATE, False, ready_name)
                        try:
                            session.win32event.SetEvent(ready)
                            poll()
                            if first_start:
                                show.assert_called_once()
                                self.assertTrue(settings.load_preference(shown, False))
                                self.assertEqual(settings.load_preference(section, ""), "Quick tutorial")
                                poll()
                                show.assert_called_once()
                            else:
                                show.assert_not_called()
                        finally:
                            ready.Close()
                            child.poll.return_value = 0

                    mocks.enter_context(patch.object(root, "mainloop", side_effect=interact))
                    session.run_preview({"Center": "DISPLAY1"}, "physical", settings=settings.defaults(("Center",)))

    def test_layout_previews_save_and_switch_current_monitor_settings(self):
        with TemporaryDirectory() as temp, ExitStack() as mocks:
            path = Path(temp) / "monitors.json"
            layouts_path = path.with_name("saved-layouts.json")
            initial = settings.defaults()
            devices = dict(zip(settings.ROLES, ("DISPLAY1", "DISPLAY2", "DISPLAY3")))
            alternate = settings.layout_snapshot(initial, devices)
            alternate["Center"]["curvature"] = 40
            single = settings.layout_snapshot(initial, ("Center",))
            settings.save([alternate, single], destination=layouts_path)
            mocks.enter_context(patch.object(settings, "PATH", path))
            root = session.tk.Tk()
            mocks.enter_context(patch.object(session.tk, "Tk", return_value=root))
            mocks.enter_context(patch.object(session.gui, "FindWindow", return_value=0))
            child = Mock()
            child.poll.return_value = None
            child.wait.return_value = 0
            mocks.enter_context(patch.object(session.subprocess, "Popen", side_effect=[Mock(), child]))

            def buttons(widget):
                for item in widget.winfo_children():
                    if isinstance(item, ttk.Button):
                        yield item
                    yield from buttons(item)

            def interact():
                save = next(button for button in buttons(root) if button.cget("text") == "Save current layout")
                save.invoke()
                save.invoke()
                previews = [button for button in buttons(root) if hasattr(button, "layout_image")]
                self.assertEqual(len(previews), 3)
                images = [root.tk.call(str(previews[i].layout_image), "data") for i in (0, 2)]
                self.assertNotEqual(*images)
                self.assertEqual(previews[2].cget("style"), "Apply.TButton")
                self.assertEqual(len(settings.load_layouts(layouts_path)), 3)
                previews[0].invoke()
                self.assertEqual(settings.load()["Center"]["curvature"], 40)
                self.assertEqual(previews[0].cget("style"), "Apply.TButton")
                self.assertEqual(previews[2].cget("style"), "TButton")
                previews[2].invoke()
                self.assertEqual(settings.load()["Center"]["curvature"], 0)
                child.terminate.assert_not_called()
                previews[1].invoke()
                child.poll.return_value = 0

            mocks.enter_context(patch.object(root, "mainloop", side_effect=interact))
            candidate, reopen = session.run_preview(devices, "physical", settings=initial)
            self.assertEqual(session.active_roles(candidate, 3), ["Center"])
            self.assertEqual(reopen, "settings")
            self.assertTrue(settings.load()["Left"]["enabled"])
            child.terminate.assert_called_once()

    def test_wallpaper_selection_matches_physical_display(self):
        with TemporaryDirectory() as temp:
            directory = Path(temp)
            engine = directory / "wallpaper64.exe"
            scene = directory / "scene.json"
            scene.touch()
            project = directory / "project.json"
            project.write_text(json.dumps({"file": scene.name}), encoding="utf-8")
            virtual = directory / "virtual.html"
            virtual.touch()
            interface = r"\\?\DISPLAY#G7"
            selections = {"Monitor0": {"file": str(virtual)}, "Monitor1": {"file": str(scene)}}
            general = {
                "user": {"monitormap": {"//?/display#g7": {"location": 1}}},
                "wallpaperconfig": {"selectedwallpapers": selections},
            }
            config = directory / "config.json"
            config.write_text(json.dumps({"User": {"general": general}}), encoding="utf-8-sig")
            with patch.object(session.api, "GetUserName", return_value="User"), patch.object(
                    session.api, "EnumDisplayDevices", return_value=SimpleNamespace(DeviceID=interface)) as identify:
                self.assertEqual(session.display_wallpaper(engine, r"\\.\DISPLAY1"), project)
                identify.assert_called_once_with(r"\\.\DISPLAY1", 0, 1)
                del selections["Monitor1"]
                config.write_text(json.dumps({"User": {"general": general}}), encoding="utf-8")
                self.assertIsNone(session.display_wallpaper(engine, r"\\.\DISPLAY1"))

    def test_live_wallpaper_is_reopened_until_black_replaces_it(self):
        with TemporaryDirectory() as temp, ExitStack() as mocks:
            directory = Path(temp)
            wallpaper = directory / "project.json"
            next_wallpaper = directory / "video.mp4"
            engine = directory / "wallpaper64.exe"
            wallpaper.touch()
            next_wallpaper.touch()
            engine.touch()
            mocks.enter_context(patch.object(settings, "PATH", directory / "monitors.json"))
            mocks.enter_context(patch.object(session, "find_wallpaper_engine", return_value=engine))
            mocks.enter_context(patch.object(session, "displays", return_value={"physical": {"Monitor": (0, 0, 1920, 1080)}}))
            browse = mocks.enter_context(patch.object(session.filedialog, "askopenfilename", return_value=str(wallpaper)))
            selection = mocks.enter_context(patch.object(session, "display_wallpaper", return_value=wallpaper))
            clock = mocks.enter_context(patch.object(session.time, "monotonic", return_value=0))
            background = mocks.enter_context(patch.object(session, "set_background"))
            panel = Mock()
            panel.px.return_value = 6
            mocks.enter_context(patch("glass_panel.Glass", return_value=panel))
            controls = Mock()
            for name, value in (("Tk", controls), ("StringVar", Mock()), ("BooleanVar", Mock())):
                mocks.enter_context(patch.object(session.tk, name, return_value=value))
            mocks.enter_context(patch.object(settings, "theme"))
            buttons = mocks.enter_context(patch.object(ttk, "Button"))
            buttons.return_value.winfo_reqheight.return_value = 30
            mocks.enter_context(patch.object(ttk, "Frame"))
            mocks.enter_context(patch.object(ttk, "Label"))
            for surface in ("Combobox", "Entry", "Checkbutton", "Radiobutton"):
                mocks.enter_context(patch.object(ttk, surface))
            mocks.enter_context(patch.object(session.gui, "FindWindow", return_value=0))
            popen = mocks.enter_context(patch.object(session.subprocess, "Popen"))

            def preview_with_action(label=None, *, change_wallpaper=False):
                child = Mock()
                child.poll.return_value = None
                child.wait.return_value = 0
                buttons.reset_mock()
                controls.after.reset_mock()
                popen.reset_mock()
                popen.side_effect = lambda args, **_: child if "--tracked" in args else Mock()

                def interact():
                    if label:
                        action = next(call.kwargs["command"] for call in buttons.call_args_list
                                      if call.kwargs["text"] == label)
                        action()
                    if change_wallpaper:
                        selection.return_value = next_wallpaper
                        clock.return_value += 3
                        poll = next(call.args[1] for call in controls.after.call_args_list
                                    if call.args[0] == 200)
                        poll()
                    child.poll.return_value = 0

                controls.mainloop.side_effect = interact
                session.run_preview({"Center": "DISPLAY1"}, "physical", settings=settings.defaults())
                return [call.args[0] for call in popen.call_args_list if call.args[0][0] == str(engine)]

            first_session = preview_with_action("Wallpaper Engine…")
            second_session = preview_with_action("Black")
            for commands in (first_session, second_session):
                opening, closing = commands
                self.assertEqual(opening[2:5], ["openWallpaper", "-file", str(wallpaper)])
                self.assertEqual(closing[2:], ["closeWallpaper", "-location", opening[6]])
            self.assertNotEqual(first_session[0][6], second_session[0][6])
            background.assert_called_once_with(None)
            self.assertEqual(preview_with_action(), [])

            browse.reset_mock()
            opening, switching, closing = preview_with_action("Follow Wallpaper Engine", change_wallpaper=True)
            self.assertEqual(opening[2:5], ["openWallpaper", "-file", str(wallpaper)])
            self.assertEqual(switching[2:7], ["openWallpaper", "-file", str(next_wallpaper),
                                             "-playInWindow", opening[6]])
            self.assertEqual(closing[2:], ["closeWallpaper", "-location", opening[6]])
            opening, closing = preview_with_action("Black")
            self.assertEqual(opening[2:5], ["openWallpaper", "-file", str(next_wallpaper)])
            self.assertEqual(closing[2:], ["closeWallpaper", "-location", opening[6]])
            self.assertEqual(preview_with_action(), [])
            browse.assert_not_called()

    def test_monitor_count_changes_require_confirmation_in_layout_editor(self):
        for label, count, accepted in (
                ("Add monitor", 3, False), ("Add monitor", 3, True),
                ("Remove Left", 4, False), ("Remove Left", 4, True),
                ("Remove Monitor 4", 5, True)):
            with self.subTest(label=label, accepted=accepted), TemporaryDirectory() as temp, ExitStack() as mocks:
                mocks.enter_context(patch.object(settings, "PATH", Path(temp) / "monitors.json"))
                panel = Mock()
                panel.px.return_value = 6
                editor_panel = Mock()
                editor_panel.prompt.return_value = accepted
                controls = Mock()
                child = Mock()
                child.poll.return_value = None
                child.wait.return_value = 0
                mocks.enter_context(patch("glass_panel.Glass", return_value=panel))
                for name, value in (("Tk", controls), ("StringVar", Mock()), ("BooleanVar", Mock())):
                    mocks.enter_context(patch.object(session.tk, name, return_value=value))
                mocks.enter_context(patch.object(settings, "theme"))
                buttons = mocks.enter_context(patch.object(ttk, "Button"))
                buttons.return_value.winfo_reqheight.return_value = 30
                mocks.enter_context(patch.object(ttk, "Frame"))
                mocks.enter_context(patch.object(ttk, "Label"))
                for surface in ("Combobox", "Entry", "Checkbutton", "Radiobutton"):
                    mocks.enter_context(patch.object(ttk, surface))
                mocks.enter_context(patch.object(session.gui, "FindWindow", return_value=1))
                mocks.enter_context(patch.object(session.win32process, "GetWindowThreadProcessId", return_value=(0, 0)))
                mocks.enter_context(patch.object(session, "available_modes", return_value={}))
                mocks.enter_context(patch.object(session, "displays", return_value={"physical": {"Monitor": (0, 0, 1920, 1080)}}))
                pose = Mock()
                mocks.enter_context(patch.object(session.subprocess, "Popen", side_effect=[pose, child]))

                def edit(*args, add_monitor, remove_monitor, **kwargs):
                    if label == "Add monitor":
                        add_monitor(editor_panel)
                    else:
                        remove_monitor(editor_panel, label.removeprefix("Remove "))
                    child.poll.return_value = 0

                mocks.enter_context(patch.object(settings, "edit", side_effect=edit))

                def open_layout_editor():
                    self.assertFalse({"Add monitor", label} &
                                     {call.kwargs["text"] for call in buttons.call_args_list})
                    action = next(call.kwargs["command"] for call in buttons.call_args_list
                                  if call.kwargs["text"] == "Edit monitor layout")
                    action()

                controls.mainloop.side_effect = open_layout_editor
                devices = {role: f"DISPLAY{i + 1}" for i, role in enumerate(settings.ALL_ROLES[:count])}
                requested = session.run_preview(devices, "physical",
                                                settings=settings.defaults(devices), capacity=5)
                message = editor_panel.prompt.call_args.args[1]
                self.assertIn("Apply your layout first", message)
                if label == "Add monitor":
                    self.assertIn("could lower frame rates", message)
                self.assertEqual(editor_panel.prompt.call_args.kwargs["confirm"], label)
                panel.prompt.assert_not_called()
                if accepted:
                    child.terminate.assert_called_once()
                    candidate = settings.defaults(devices)
                    if label == "Add monitor":
                        candidate.update(settings.defaults(("Monitor 4",)))
                    else:
                        candidate[label.removeprefix("Remove ")]["enabled"] = False
                    self.assertEqual(requested, (candidate, "editor"))
                else:
                    child.terminate.assert_not_called()
                    self.assertIsNone(requested)

    def test_refresh_verification_exercises_saved_five_monitor_layout(self):
        groups = {"center": ["c0"], "left": ["l0", "l1", "l2"], "right": ["r0"]}
        layout = settings.defaults(settings.ALL_ROLES[:5])
        with patch.object(session, "virtual_groups", return_value=groups), \
             patch.object(settings, "load", return_value=layout), \
             patch.object(session, "configure", return_value=({}, {})) as configure, \
             patch.object(session, "run_preview", return_value=None):
            session.run_layout("physical", ["c0", "l0", "r0"], verify=True)
            self.assertEqual(list(configure.call_args.args[1]), list(layout))
            groups["left"].pop()
            with self.assertRaisesRegex(RuntimeError, "Monitor 5"):
                session.run_layout("physical", ["c0", "l0", "r0"], verify=True)

    def test_failed_add_restores_previous_profile_and_outputs(self):
        groups = {"center": ["c0"], "left": ["l0", "l1"], "right": ["r0"]}
        base = settings.defaults()
        expanded = settings.defaults(settings.ALL_ROLES[:4])
        heads = ["c0", "l0", "r0"]
        devices = dict(zip(settings.ROLES, heads))
        with patch.object(session, "virtual_groups", return_value=groups), \
             patch.object(settings, "load", return_value=base), patch.object(settings, "save", return_value=None) as save, \
             patch.object(session, "configure", side_effect=[(devices, {}), ({**devices, "Monitor 4": "l1"}, {}), (devices, {})]) as configure, \
             patch.object(session, "run_preview", side_effect=[(expanded, "editor"), session.PreviewStartupError(), None]) as preview:
            session.run_layout("physical", heads)
            original_slots, new_slots, restored_slots = [call.args[1] for call in configure.call_args_list]
            self.assertEqual(new_slots, {**original_slots, "Monitor 4": ("left", 1)})
            self.assertEqual(restored_slots, original_slots)
            save.assert_not_called()
            self.assertEqual([call.args[6] for call in preview.call_args_list], [None, "editor", None])

    def test_removing_middle_monitor_keeps_other_roles_on_their_outputs(self):
        groups = {"center": ["c0"], "left": ["l0", "l1", "l2"], "right": ["r0"]}
        base = settings.defaults(settings.ALL_ROLES[:5])
        reduced = {**base, "Monitor 4": {**base["Monitor 4"], "enabled": False}}
        expected = {"Center": ("center", 0), "Left": ("left", 0), "Right": ("right", 0),
                    "Monitor 5": ("left", 2)}
        with patch.object(session, "virtual_groups", return_value=groups), \
             patch.object(settings, "load", return_value=base), patch.object(settings, "save", return_value=None) as save, \
             patch.object(session, "configure", return_value=({}, {})) as configure, \
             patch.object(session, "run_preview", side_effect=lambda *args: (reduced, "settings") if args[-1] is None else args[-1]()):
            session.run_layout("physical", ["c0", "l0", "r0"])
            self.assertEqual(configure.call_args.args[1], expected)
            save.assert_called_once_with(reduced)
            self.assertEqual(session.active_roles(reduced, 5), list(expected))

    def test_extra_monitors_keep_existing_desktop_positions(self):
        panes = settings.defaults(settings.ALL_ROLES)
        previous = {}
        for count in range(3, len(settings.ALL_ROLES) + 1):
            roles = settings.ALL_ROLES[:count]
            current = session.native_rects(panes, roles)
            self.assertEqual({role: current[role] for role in previous}, previous)
            previous = current

    def test_automatic_layout_connects_offset_square_monitors_on_the_right(self):
        roles = settings.ALL_ROLES[:5]
        panes = settings.defaults(roles)
        panes["Center"].update(width=3840, height=2160, y=23, scale=104)
        panes["Left"].update(orientation=1, scale=188, x=-2.5, y=-1.5)
        panes["Right"].update(width=1080, height=1080, scale=115, y=-29, x=4)
        panes["Monitor 4"].update(y=-25, scale=300)
        panes["Monitor 5"].update(width=1080, height=1080, scale=205, x=59, y=60)

        rects = session.native_rects(panes, roles)
        upper = rects["Right"]
        lower = rects["Monitor 5"]
        self.assertEqual(upper[0], rects["Center"][2])
        self.assertEqual(lower[0], upper[0])
        self.assertLessEqual(upper[3], lower[1])
        for left, top, right, bottom in (upper, lower):
            self.assertEqual((right - left, bottom - top), (1080, 1080))

        panes["Right"].update(desktop_x=10000, desktop_y=0)
        with self.assertRaisesRegex(ValueError, "share an edge"):
            session.native_rects(panes, ("Center", "Right"))

    def test_fast_relaunch_reuses_both_named_adapters_without_elevation(self):
        groups = {"right": ["r0","r1","r2"], "base": ["c0","c1","c2"], "left": ["l0","l1","l2"]}
        current = {"physical": {"Flags": 1}, "c0": {"Flags": 0}, "l1": {"Flags": 0}}
        for flag in ("--persistent-adapters", "--isolated-adapters"):
            with self.subTest(flag=flag), ExitStack() as mocks:
                for name, value in (("displays", current), ("virtual_groups", groups),
                                    ("persistent_groups", ["left","right"]), ("snapshot_windows", [])):
                    mocks.enter_context(patch.object(session, name, return_value=value))
                mocks.enter_context(patch.object(session.sys, "argv", ["launcher",flag]))
                mocks.enter_context(patch.object(session.api,"EnumDisplaySettings",return_value=object()))
                mocks.enter_context(patch.object(session.api,"GetCursorPos",return_value=(0,0)))
                elevated = mocks.enter_context(patch.object(session,"isolated_sources"))
                run = mocks.enter_context(patch.object(session,"run_layout"))
                restore = mocks.enter_context(patch.object(session.recovery,"restore"))
                mocks.enter_context(patch.object(session.recovery, "write"))
                mocks.enter_context(patch.object(session.recovery, "finish"))
                session.session()
                elevated.assert_not_called()
                run.assert_called_once_with("physical", ["c0","l0","r0"], False, None)
                restore.assert_called_once_with(session, [])

    def test_relaunch_requires_one_physical_output_and_disallows_a_virtual_primary(self):
        groups = {"base": ["virtual"]}
        for current in (
            {"physical": {"Flags": 0}, "virtual": {"Flags": 1}},
            {"physical": {"Flags": 1}, "other": {"Flags": 0}},
        ):
            with self.subTest(current=current), self.assertRaisesRegex(RuntimeError, "Windows Display Settings"):
                session.physical_output(current, groups, allow_active_virtual=True)

    def test_one_failed_window_does_not_skip_later_cleanup(self):
        place = Mock(side_effect=[OSError("gone"), None])
        windows = [(1,8,()), (2,8,())]
        with patch.object(session, "USER"), patch.object(session, "stage"), patch.object(session, "commit"), \
             patch.object(session.gui,"IsWindow",return_value=True), \
             patch.object(session.win32process,"GetWindowThreadProcessId",return_value=(0,8)), \
             patch.object(session.gui,"SetWindowPlacement",place), patch.object(session.api,"SetCursorPos") as pointer:
            with self.assertRaisesRegex(RuntimeError,"window 1"):
                session.restore_session("physical", None, {}, windows, (20,10))
            self.assertEqual(place.call_count,2)
            pointer.assert_called_once_with((20,10))

    def test_rejected_primary_keeps_sources_and_restores_pointer(self):
        with patch.object(session,"USER"), patch.object(session,"stage",side_effect=OSError("mode rejected")) as stage, \
             patch.object(session,"commit") as commit, patch.object(session.api,"SetCursorPos") as pointer:
            with self.assertRaisesRegex(RuntimeError,"physical"):
                session.restore_session("physical",None,{"virtual":SimpleNamespace()},[],(1,2))
            self.assertEqual(stage.call_count,1)
            commit.assert_not_called()
            pointer.assert_called_once()

    def test_temporary_defaults_preserve_saved_profile(self):
        profile = settings.defaults()
        profile["Center"]["scale"] = 87
        with patch.object(session,"virtual_groups",return_value={"k":["v"]}), \
             patch.object(settings,"load",return_value=profile), patch.object(settings,"save") as save, \
             patch.object(session,"configure",side_effect=[RuntimeError("temporary failure"),({"Center": "v"},{})]), \
             patch.object(session,"run_preview",return_value=None) as preview:
            session.run_layout("p",["v"],False)
            save.assert_not_called()
            self.assertEqual(preview.call_args.args[3], settings.defaults())
