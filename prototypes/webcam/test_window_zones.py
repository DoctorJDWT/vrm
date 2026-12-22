import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import desktop_session as session
import monitor_settings as ms
import window_zones as wz


class WindowZoneTests(unittest.TestCase):
    def test_moving_main_desktop_swaps_app_and_persists_role(self):
        manager = object.__new__(wz.WindowManager)
        manager.main, manager.projector, manager.home_display = "Center", 234, None
        manager.zones = {"Center": (), "Left": ()}
        manager.assigned = {42: ("Left", 8, "original placement")}
        manager.sync = Mock()
        def move(hwnd, role):
            manager.assigned[hwnd] = (role, 8, "original placement")
        manager.assign = Mock(side_effect=move)
        with tempfile.TemporaryDirectory() as folder, patch.object(ms, "PATH", Path(folder)/"monitors.json"), \
             patch.object(wz, "gui") as gui, patch.object(wz.win32process, "GetWindowThreadProcessId", return_value=(1, 8)):
            manager.set_main("Left")
            self.assertEqual(ms.load_preference(ms.PATH.with_name("window-main-zone.json"), ""), "Left")
            self.assertEqual(manager.main, "Left")
            manager.assign.assert_called_once_with(42, "Center")
            manager.sync.assert_called_once_with("Left")
            gui.PostMessage.assert_called_once_with(234, 0x8068, 1, 0)

    def test_seed_uses_enabled_monitor_roles(self):
        layout = ms.defaults(ms.ALL_ROLES[:5])
        layout["Left"]["enabled"] = False
        with patch.object(ms, "load", return_value=layout):
            zones = wz.from_monitor_layout(.7)
        self.assertEqual(list(zones), ["Center", "Right", "Monitor 4", "Monitor 5"])
        for l,t,r,b in zones.values():
            self.assertTrue(0 <= l < r <= 1 and 0 <= t < b <= 1)

    def test_pixel_coordinates_and_overlap_on_offset_output(self):
        zones = wz.pixel_zones({"Center": [0,0,1,1], "Left": [0,0,.5,.5]}, (-200,100,800,600))
        self.assertEqual(zones["Left"], (-200,100,300,350))
        self.assertEqual(wz.zone_at(zones, (0,200)), "Left")
        self.assertEqual(wz.zone_at(zones, (300,350)), "Center")
        self.assertIsNone(wz.zone_at(zones, (800,100)))

    def test_independent_zone_file_and_validation(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(wz, "ZONE_PATH", Path(folder)/"zones.json"):
            layout = {"Center": [.1,.2,.9,1]}
            wz.ZONE_PATH.write_text(json.dumps(layout))
            with patch.object(ms, "load", side_effect=AssertionError):
                self.assertEqual(wz.load_zones(.7), layout)
            wz.ZONE_PATH.write_text('{"Center":[0,0,0.8,2]}')
            with self.assertRaises(ValueError):
                wz.load_zones(.7)

    def test_borderless_fullscreen_gets_zone_dimensions_and_size_notifications(self):
        manager = object.__new__(wz.WindowManager)
        manager.bounds = (0, 0, 3840, 2160)
        manager.zones = {"Center": (100, 200, 1100, 800)}
        manager.cooldown, manager.status = {}, Mock()
        with patch.object(wz, "USER") as user, patch.object(wz, "gui") as gui:
            user.IsZoomed.return_value = False
            gui.GetWindowLong.return_value = wz.con.WS_POPUP
            gui.GetWindowRect.side_effect = [manager.bounds, manager.zones["Center"]]
            gui.GetWindowText.return_value = "Browser"
            manager.place(42, "Center")
            gui.SetWindowPos.assert_called_once_with(42, 0, 100, 200, 1000, 600,
                wz.con.SWP_NOZORDER | wz.con.SWP_NOACTIVATE | wz.con.SWP_NOSENDCHANGING)

    def test_hybrid_uses_one_native_source_for_the_chosen_home_role(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(ms, "PATH", Path(folder) / "monitors.json"):
            workspace = wz.WindowWorkspace(.7)
            settings = ms.defaults()
            settings["Left"]["width"] = 1280
            settings["Left"]["height"] = 720
            ready = Mock()

            def preview(devices, output, **options):
                self.assertEqual(devices, {"Center": "physical", "Left": "virtual", "Right": "physical"})
                self.assertEqual(output, "physical")
                self.assertEqual(workspace.home, "Left")
                self.assertEqual(workspace.home_display, "virtual")
                options["on_ready"]()

            with patch.object(workspace, "settings", return_value=settings), \
                 patch.object(session, "configure", return_value=({"Center": "virtual"}, {})) as configure, \
                 patch.object(session, "run_preview", side_effect=preview):
                wz.run(None, .7, ready, workspace=workspace, output="physical",
                       home_slot=("adapter", 0), home="Left")
            output, slots, native = configure.call_args.args
            self.assertEqual((output, slots), ("physical", {"Center": ("adapter", 0)}))
            self.assertEqual((native["Center"]["width"], native["Center"]["height"]), (1280, 720))
            self.assertEqual(ms.load_preference(Path(folder) / "hybrid-home-zone.json", ""), "Left")
            ready.assert_called_once()

    def test_hybrid_does_not_bind_app_that_stays_on_home_display(self):
        manager = object.__new__(wz.WindowManager)
        manager.home_bounds, manager.bounds = (0, 0, 1920, 1080), (1920, 0, 5760, 2160)
        manager.zones = {"Left": (2200, 100, 3200, 700)}
        manager.main, manager.wallpaper_title = "Center", None
        manager.excluded, manager.assigned, manager.cooldown = set(), {}, {}
        manager.sync, manager.status = Mock(), Mock()
        with patch.object(wz, "eligible", return_value=True), patch.object(wz, "USER") as user, \
             patch.object(wz.win32process, "GetWindowThreadProcessId", return_value=(1, 8)), \
             patch.object(wz, "gui") as gui:
            user.IsZoomed.return_value = False
            gui.IsIconic.return_value = False
            gui.GetWindowRect.return_value = (100, 100, 1100, 700)
            gui.GetWindowText.return_value = "App"
            manager.assign(42, "Left")
            self.assertEqual(gui.SetWindowPos.call_count, 2)
            self.assertTrue(gui.SetWindowPos.call_args.args[-1] & wz.con.SWP_NOSENDCHANGING)
            gui.SetWindowPlacement.assert_called_once_with(42, gui.GetWindowPlacement.return_value)
        self.assertEqual(manager.assigned, {})
        manager.sync.assert_not_called()

    def test_fullscreen_during_cooldown_is_rechecked_after_transition(self):
        manager = object.__new__(wz.WindowManager)
        manager.bounds = (0, 0, 3840, 2160)
        manager.zones = {"Center": (100, 200, 1100, 800)}
        manager.dragging, manager.pending = set(), {}
        manager.cooldown, manager.assigned = {42: 10.25}, {42: ("Center", 8, None)}
        manager.root, manager.place = Mock(), Mock()
        with patch.object(wz, "eligible", return_value=True), patch.object(wz, "USER"), \
             patch.object(wz.win32process, "GetWindowThreadProcessId", return_value=(1, 8)), \
             patch.object(wz.gui, "GetWindowRect", return_value=manager.bounds), \
             patch.object(wz.time, "monotonic", side_effect=[10.0, 10.26]):
            manager.check_fullscreen(42)
            manager.root.after.assert_called_once_with(250, manager.check_fullscreen, 42)
            manager.place.assert_not_called()
            manager.check_fullscreen(42)
            manager.place.assert_called_once_with(42, "Center")

    def test_mode_switch_restores_monitor_before_starting_window_workspace(self):
        order = []
        with tempfile.TemporaryDirectory() as folder, patch.object(ms, "PATH", Path(folder)/"monitors.json"), \
             patch.object(session.sys, "argv", ["host", "--persistent-adapters"]), \
             patch.object(session.recovery, "restore"), patch.object(session.recovery, "isolate_physical_displays"), patch.object(session, "session",
                 side_effect=lambda ready: (order.append("monitor"), ready()) and "window"), \
             patch.object(wz, "run", side_effect=lambda stop, width, ready, notice: (order.append("window"), ready()) and None), \
             patch.object(session.win32event, "CreateMutex", return_value=Mock()), \
             patch.object(session.win32event, "CreateEvent", return_value=Mock()), \
             patch.object(session.win32event, "WaitForSingleObject", return_value=0), \
             patch.object(session.win32event, "ReleaseMutex"), patch.object(session.win32event, "ResetEvent"):
            session.launch(first_run=lambda: order.append("monitor preflight"))
            self.assertEqual(order, ["monitor preflight", "monitor", "window"])
            self.assertEqual(json.loads(ms.PATH.with_name("workspace-mode.json").read_text()), "window")

    def test_restart_relaunches_current_mode_and_keeps_zone_assignments(self):
        workspace = Mock(returning={42: ("Right", 123)})
        for mode in ("monitor", "window", "hybrid"):
            with self.subTest(mode=mode), \
                 patch.object(session.sys, "argv", ["desktop_session.py", f"--{mode}-mode", "--camera", "2"]), \
                 patch.object(session.recovery, "session_guard") as guard, \
                 patch.object(session.subprocess, "Popen") as spawn, \
                 patch.dict(session.os.environ, {}), patch("windows_startup.migrate_legacy"), \
                 patch.object(session, "session") as monitor, patch.object(wz, "run") as window, \
                 patch.object(session.win32event, "WaitForSingleObject", return_value=session.win32event.WAIT_TIMEOUT):
                spawn.side_effect = lambda *args, **kwargs: guard.return_value.__exit__.assert_called_once()
                run = window if mode == "window" else monitor
                run.side_effect = ["restart" if mode == "monitor" else
                                   wz.WindowModeChange("restart", workspace, "Left"), None]
                session.launch()
                run.assert_called_once()
                spawn.assert_called_once()
                command = spawn.call_args.args[0]
                self.assertEqual(command[3:], ["--camera", "2"])
                session.sys.argv = command[2:]
                session.os.environ.update(spawn.call_args.kwargs["env"])
                session.launch()
                self.assertNotIn("VRM_RESTART_STATE", session.os.environ)
                self.assertEqual(run.call_count, 2)
                if mode != "monitor":
                    self.assertEqual(run.call_args.kwargs["workspace"].returning, workspace.returning)
                if mode == "hybrid":
                    self.assertEqual(run.call_args.kwargs["home"], "Left")

    def test_installed_restart_uses_packaged_entry_without_startup_flags(self):
        with patch.object(session.sys, "argv", ["workspace.py", "--persistent-adapters"]), \
             patch.object(session.subprocess, "Popen") as spawn:
            session.restart_host("monitor", ["--persistent-adapters"], None)
            self.assertEqual(spawn.call_args.args[0], [session.sys.executable, "-E", "-s", "-B",
                                                       str(Path("workspace.py").resolve())])

    def test_shutdown_cancels_manual_restart(self):
        with patch.object(session.sys, "argv", ["host", "--monitor-mode"]), \
             patch.object(session.recovery, "session_guard"), patch.object(session, "session", return_value="restart"), \
             patch.object(session.win32event, "WaitForSingleObject", return_value=0), \
             patch("windows_startup.migrate_legacy"), patch.object(session, "restart_host") as restart:
            session.launch()
            restart.assert_not_called()

    def test_display_recovery_retries_are_bounded_and_keep_hybrid_placements(self):
        workspace, preflight = Mock(), Mock()
        request = wz.WindowModeChange("recover-display", workspace, "Left")
        with patch.object(session.sys, "argv", ["host", "--hybrid-mode"]), \
             patch.object(session.recovery, "restore"), patch.object(session.recovery, "isolate_physical_displays"), \
             patch.object(session, "session", side_effect=[request] * 4 + [None]) as run, \
             patch.object(session.win32event, "CreateMutex", return_value=Mock()), \
             patch.object(session.win32event, "CreateEvent", return_value=Mock()), \
             patch.object(session.win32event, "WaitForSingleObject",
                              side_effect=[0] + [session.win32event.WAIT_TIMEOUT] * 7) as wait, \
             patch.object(session.win32event, "ReleaseMutex"), patch.object(session.win32event, "ResetEvent"):
            session.launch(first_run=preflight)
        self.assertGreater(wait.call_args.args[1], 50000)
        self.assertEqual(run.call_count, 5)
        self.assertIs(run.call_args.kwargs["workspace"], workspace)
        self.assertEqual(run.call_args.kwargs["home"], "Left")
        preflight.assert_called_once_with()

    def test_each_wake_reopens_managed_adapters_in_the_same_mode(self):
        from contextlib import contextmanager, nullcontext
        workspace = Mock()
        request = wz.WindowModeChange("resume-workspace", workspace, "Left")
        lifetimes = []

        @contextmanager
        def adapters(roles):
            lifetimes.append(("open", roles))
            try:
                yield
            finally:
                lifetimes.append(("close", roles))

        with patch.object(session.sys, "argv", ["host", "--hybrid-mode"]), \
             patch.object(session.recovery, "session_guard", return_value=nullcontext(object())), \
             patch.object(session.win32event, "WaitForSingleObject", return_value=session.win32event.WAIT_TIMEOUT), \
             patch("windows_startup.migrate_legacy"), \
             patch.object(session, "session", side_effect=[request, request, None]) as run:
            session.launch(adapter_session=adapters)
        self.assertEqual(lifetimes, [("open", ("Center",)), ("close", ("Center",))] * 3)
        self.assertIs(run.call_args.kwargs["workspace"], workspace)
        self.assertEqual(run.call_args.kwargs["home"], "Left")

    def test_rebuild_retries_declined_modes_without_replacing_saved_layout(self):
        from contextlib import nullcontext
        failure = session.recovery.DisplayTransitionError('Windows declined display mode')
        for failures in (1, 5):
            with self.subTest(failures=failures), patch.object(session.sys, 'argv', ['host', '--monitor-mode']), \
                 patch.object(session.recovery, 'session_guard', return_value=nullcontext(object())), \
                 patch.object(session.recovery, 'restore') as restore, patch.object(ms, 'save') as save, \
                 patch.object(ms, 'load', return_value=ms.defaults()), patch('windows_startup.migrate_legacy'), \
                 patch.object(session.win32event, 'WaitForSingleObject', return_value=session.win32event.WAIT_TIMEOUT), \
                 patch.object(session, 'session', side_effect=['recover-display'] + [failure] * failures + [None]) as run:
                if failures == 5:
                    with self.assertRaises(session.recovery.DisplayTransitionError):
                        session.launch(adapter_session=lambda roles: nullcontext())
                else:
                    session.launch(adapter_session=lambda roles: nullcontext())
                self.assertEqual(restore.call_count, min(failures, 4))
                self.assertEqual(run.call_args.kwargs['roles'], run.call_args_list[0].kwargs['roles'])
                save.assert_not_called()
