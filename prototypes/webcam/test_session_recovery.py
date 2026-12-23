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
    def test_watchdog_counts_idle_progress_and_requires_continuous_awake_time(self):
        with ExitStack() as resources, patch.object(session.api, 'GetCursorPos') as cursor:
            watch = session.ProjectionWatchdog(resources, 'Local\\VRMTest-' + session.uuid.uuid4().hex)
            for second in range(30):
                self.assertIsNone(watch.check(second, True))
            for second in range(30, 60):
                watch.sample.pack_into(watch.mapping, 0, second, 80, 7, 1, 2)
                self.assertIsNone(watch.check(second, True))
            for second in range(60, 100):
                self.assertIsNone(watch.check(second, False))
            for second in range(150, 170):
                self.assertIsNone(watch.check(second, True))
            cursor.side_effect = session.pywintypes.error(5, 'GetCursorPos', 'locked')
            self.assertIsNone(watch.check(170, True))
            cursor.side_effect = None
            for second in range(171, 190):
                self.assertIsNone(watch.check(second, True))
            watch.sample.pack_into(watch.mapping, 0, 59, 80, 7, 1, 4)
            self.assertIn('stage=present, presents=80, slot_timeouts=7', watch.check(190, True))

    def test_watchdog_recovers_a_live_child_that_ignores_close(self):
        tracker, child = Mock(), Mock()
        tracker.poll.return_value = 0
        child.poll.return_value = None
        child.wait.side_effect = [session.subprocess.TimeoutExpired('projector', 5), -1]
        child.kill.side_effect = lambda: setattr(child.poll, 'return_value', -1)
        with TemporaryDirectory() as folder, ExitStack() as mocks:
            mocks.enter_context(patch.object(settings, 'PATH', Path(folder) / 'monitors.json'))
            mocks.enter_context(patch.object(session.subprocess, 'Popen', side_effect=[tracker, child]))
            mocks.enter_context(patch.object(session.gui, 'FindWindow', return_value=123))
            mocks.enter_context(patch.object(session.win32process, 'GetWindowThreadProcessId', return_value=(0, child.pid)))
            post = mocks.enter_context(patch.object(session.gui, 'PostMessage'))
            mocks.enter_context(patch.object(session.ProjectionWatchdog, 'check', return_value='stalled'))
            stable = mocks.enter_context(patch.object(session, 'wait_for_stable_displays', return_value=True))
            result = session.run_preview({'Center': 'DISPLAY1'}, 'physical', settings=settings.defaults(('Center',)))
        self.assertEqual(result, 'recover-display')
        post.assert_called_once_with(123, session.con.WM_CLOSE, 0, 0)
        child.kill.assert_called_once()
        stable.assert_called_once()

    def test_settings_destinations_migrate_without_losing_priority_or_help(self):
        self.assertEqual(session.remembered_page("Advanced"), "Performance")
        self.assertEqual(session.remembered_page("Workspace"), "Displays")
        self.assertEqual(session.remembered_page("Displays & performance"), "Displays")
        self.assertEqual(session.remembered_page("Quick tutorial"), "Help & recovery")
        self.assertEqual(session.remembered_page({}), "Displays")
        for destination in session.SECTIONS:
            self.assertEqual(session.remembered_page(destination), destination)

    def test_unchanged_layout_reattaches_once_and_changed_layout_rebuilds(self):
        devices = {'Center': 'center'}
        for after, second, expected in [('same', None, None), ('same', 'recover-display', 'recover-display'),
                                        ('same', session.PreviewStartupError(), 'recover-display'),
                                        ('changed', None, 'recover-display')]:
            with self.subTest(after=after, second=second), \
                 patch.object(session, 'virtual_groups', return_value={'adapter': ['center']}), \
                 patch.object(settings, 'load', return_value=settings.defaults(('Center',))), \
                 patch.object(session, 'configure_physical_refresh'), \
                 patch.object(session, 'configure', return_value=(devices, {})) as configure, \
                 patch.object(session, 'projection_signature', side_effect=['same', after]), \
                 patch.object(session, 'run_preview', side_effect=['recover-display', second]) as preview:
                self.assertEqual(session.run_layout('screen', ['center'], roles=('Center',)), expected)
                configure.assert_called_once()
                self.assertEqual(preview.call_count, 2 if after == 'same' else 1)
                if after == 'same':
                    self.assertIs(preview.call_args_list[0].args[3], preview.call_args_list[1].args[3])

    def test_screen_power_is_independent_from_system_suspend(self):
        with ExitStack() as resources:
            power = session.WorkspacePower(resources)
            for state, off in ((0, True), (2, False), (0, True), (1, False)):
                data = session.ctypes.create_string_buffer(session.CONSOLE_DISPLAY_STATE +
                    (4).to_bytes(4, 'little') + state.to_bytes(4, 'little'))
                session.gui.SendMessage(power.hwnd, session.con.WM_POWERBROADCAST,
                                        session.POWER_SETTING_CHANGE, session.ctypes.addressof(data))
                self.assertEqual(power.screen_off, off)
                self.assertFalse(power.resumed)

    def test_monitor_off_does_not_exhaust_the_wake_deadline(self):
        unavailable = session.pywintypes.error(6, 'GetCursorPos', 'Invalid handle')
        with patch.object(session.api, 'GetCursorPos', side_effect=[unavailable, None, None, None]), \
             patch.object(session.time, 'monotonic', side_effect=[0, 70, 71, 200, 201, 202]), \
             patch.object(session, 'virtual_groups', return_value={'v': ['virtual']}), \
             patch.object(session, 'displays', side_effect=[{'virtual': {}}, {'screen': {}}, {'screen': {}}]), \
             patch.object(session.win32event, 'WaitForSingleObject', return_value=session.win32event.WAIT_TIMEOUT):
            self.assertTrue(session.wait_for_stable_displays('screen', None, object()))

    def test_power_broadcast_rebuilds_even_if_projector_has_stopped_responding(self):
        tracker, child = Mock(), Mock()
        tracker.poll.return_value = 0
        child.poll.return_value = None
        child.wait.side_effect = [session.subprocess.TimeoutExpired("projector", 5), -1]
        child.kill.side_effect = lambda: setattr(child.poll, "return_value", -1)
        power_window = session.WorkspacePower

        def suspend_and_resume(resources):
            power = power_window(resources)
            def broadcast(event):
                session.gui.SendMessage(power.hwnd, session.con.WM_POWERBROADCAST, event, 0)
            broadcast(session.con.PBT_APMRESUMESUSPEND)
            self.assertFalse(power.resumed)
            broadcast(session.con.PBT_APMSUSPEND)
            self.assertTrue(power.suspended)
            broadcast(session.con.PBT_APMRESUMEAUTOMATIC)
            self.assertFalse(power.suspended)
            return power

        with TemporaryDirectory() as folder, ExitStack() as mocks:
            mocks.enter_context(patch.object(settings, "PATH", Path(folder) / "monitors.json"))
            mocks.enter_context(patch.object(session, "WorkspacePower", side_effect=suspend_and_resume))
            mocks.enter_context(patch.object(session.subprocess, "Popen", side_effect=[tracker, child]))
            mocks.enter_context(patch.object(session.gui, "FindWindow", return_value=0))
            stable = mocks.enter_context(patch.object(session, "wait_for_stable_displays", return_value=True))
            result = session.run_preview({"Center": "DISPLAY1"}, "physical", settings=settings.defaults(("Center",)))
        self.assertEqual(result, "resume-workspace")
        stable.assert_called_once()
        child.kill.assert_called_once()
        tracker.wait.assert_called_once_with(timeout=5)

    def test_wake_wait_accepts_renumbering_after_consecutive_stable_samples(self):
        missing = {"virtual": {}}
        moved = {"DISPLAY9": {"Flags": 0}, "virtual": {}}
        changed = {"DISPLAY9": {"Flags": 1}, "virtual": {}}
        with patch.object(session.api, "GetCursorPos"), patch.object(session, "virtual_groups", return_value={"v": ["virtual"]}), \
             patch.object(session.recovery, "monitor_id", return_value="physical-id"), \
             patch.object(session, "displays", side_effect=[missing, moved, changed, changed]), \
             patch.object(session.win32event, "WaitForSingleObject", return_value=session.win32event.WAIT_TIMEOUT) as wait:
            self.assertTrue(session.wait_for_stable_displays("DISPLAY1", "physical-id", object()))
            self.assertEqual(wait.call_count, 3)
        with patch.object(session.api, "GetCursorPos", side_effect=session.pywintypes.error(5, "GetCursorPos", "locked")), \
             patch.object(session.win32event, "WaitForSingleObject", return_value=0):
            self.assertFalse(session.wait_for_stable_displays("DISPLAY1", "physical-id", object()))

    def test_cursor_snapshot_retries_access_denied_and_returns_real_position(self):
        denied = session.pywintypes.error(5, "GetCursorPos", "Access is denied.")
        with patch.object(session.api, "GetCursorPos", side_effect=[denied, (40, 80)]), \
             patch.object(session.recovery.time, "sleep") as sleep:
            self.assertEqual(session.recovery.desktop_cursor(), (40, 80))
            sleep.assert_called_once()

    def test_cursor_snapshot_propagates_other_errors_and_expired_access_denial(self):
        for code, timeout in ((6, None), (5, 0)):
            error = session.pywintypes.error(code, "GetCursorPos", "failed")
            with self.subTest(code=code), patch.object(session.api, "GetCursorPos", side_effect=error), \
                 patch.object(session.recovery.time, "sleep") as sleep:
                with self.assertRaises(session.pywintypes.error) as caught:
                    session.recovery.desktop_cursor(timeout)
                self.assertIs(caught.exception, error)
                sleep.assert_not_called()

    def test_managed_adapters_wait_for_registration_and_disconnect_on_session_failure(self):
        order = []
        service, ready, stop = Mock(), Mock(), Mock()
        with ExitStack() as mocks:
            groups = {"base": ["c"], "side": ["l"]}
            mocks.enter_context(patch.object(session, "virtual_groups", side_effect=[{}, groups, groups, groups]))
            mocks.enter_context(patch.object(session.time, "monotonic", side_effect=range(0, 90, 3)))
            mocks.enter_context(patch.object(session, "persistent_groups", return_value=["side"]))
            mocks.enter_context(patch.object(session.recovery, "single_head_driver", ExitStack))
            mocks.enter_context(patch.object(session, "displays", return_value={"physical": {"Flags": 1}}))
            mocks.enter_context(patch.object(session.api, "EnumDisplaySettings"))
            mocks.enter_context(patch.object(session.api, "GetCursorPos"))
            mocks.enter_context(patch.object(session.recovery, "write", side_effect=lambda *_: order.append("save")))
            mocks.enter_context(patch.object(session.recovery, "restore",
                                              side_effect=lambda *_, **__: order.append("restore")))
            mocks.enter_context(patch.object(session, "open_adapter_service", return_value=service))
            start = mocks.enter_context(patch.object(session.win32service, "StartService"))
            wait = mocks.enter_context(patch.object(session, "wait_adapter_service"))
            mocks.enter_context(patch.object(session.win32event, "CreateEvent", side_effect=[ready, stop]))
            mocks.enter_context(patch.object(session.win32event, "SetEvent",
                                              side_effect=lambda _: order.append("disconnect")))
            with self.assertRaisesRegex(RuntimeError, "projector failed"), session.connected_adapters(legacy=True, roles=("Center", "Left")):
                order.append("run")
                raise RuntimeError("projector failed")
        self.assertEqual(order, ["save", "save", "run", "disconnect", "restore"])
        self.assertEqual(start.call_args.args[0], service)
        self.assertEqual(start.call_args.args[1][-2:], ["legacy", "5"])
        self.assertEqual([args.args for args in wait.call_args_list], [(service, ready), (service,)])

    def test_installed_adapter_service_opens_without_elevation(self):
        from win32com.shell import shell
        with ExitStack() as mocks:
            manager = mocks.enter_context(patch.object(session.win32service, "OpenSCManager"))
            service = mocks.enter_context(patch.object(session.win32service, "OpenService"))
            close = mocks.enter_context(patch.object(session.win32service, "CloseServiceHandle"))
            elevate = mocks.enter_context(patch.object(shell, "ShellExecuteEx"))
            for legacy in (True, False):
                with ExitStack() as handles:
                    self.assertIs(session.open_adapter_service(handles, legacy), service.return_value)
            self.assertEqual(close.call_count, 4)
            service.assert_called_with(manager.return_value, "VrmDisplayAdapters",
                session.win32service.SERVICE_START | session.win32service.SERVICE_QUERY_STATUS)
            elevate.assert_not_called()

    def test_driver_count_restored_after_failed_launch_preserving_other_edits(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "vdd_settings.xml"
            original = b"<vdd_settings><monitors><count>12</count></monitors><gpu>A</gpu></vdd_settings>"
            path.write_bytes(original)
            with self.assertRaises(ValueError), session.recovery.single_head_driver(path, Path(folder) / "count"):
                active = path.read_bytes()
                self.assertIn(b"<count>1 </count>", active)
                path.write_bytes(active.replace(b"<gpu>A", b"<gpu>B"))
                raise ValueError()
            self.assertEqual(path.read_bytes(), original.replace(b"<gpu>A", b"<gpu>B"))

    def test_sparse_profile_selects_only_its_adapter_slots(self):
        profile = settings.defaults(("Center", "Left", "Right", "Monitor 5", "Monitor 9"))
        profile["Left"]["enabled"] = False
        roles = session.active_roles(profile, len(settings.ALL_ROLES))
        self.assertEqual([session.ROLE_SLOTS[role] for role in roles], [2, 1, 4, 8])

    def test_recommends_only_higher_rates_supported_by_both_displays(self):
        physical = SimpleNamespace(PelsWidth=2160, PelsHeight=3840, DisplayOrientation=1, DisplayFrequency=120)
        center = dict(width=1920, height=1080)
        modes = {"physical": {(3840, 2160): {120, 144, 165, 240}},
                 "center": {(1920, 1080): {120, 144, 240}}}
        with patch.object(session, "available_modes", side_effect=modes.__getitem__):
            self.assertEqual(session.higher_physical_refresh("physical", physical, "center", center), 144)
            self.assertIsNone(session.higher_physical_refresh("physical", physical, "center",
                                                             dict(center, refresh_hz=120)))

    def test_first_run_high_refresh_choices_are_saved_before_applying(self):
        for accepted in (True, False):
            with self.subTest(accepted=accepted), TemporaryDirectory() as folder, ExitStack() as mocks:
                path = Path(folder) / "monitors.json"
                mocks.enter_context(patch.object(settings, "PATH", path))
                physical = SimpleNamespace(DisplayFrequency=120)
                desired = SimpleNamespace(DisplayFrequency=120)
                observed = SimpleNamespace(DisplayFrequency=165)
                mocks.enter_context(patch.object(session.api, "EnumDisplaySettings",
                                                 side_effect=[physical, desired, observed]))
                mocks.enter_context(patch.object(session, "higher_physical_refresh", return_value=165))
                offer = mocks.enter_context(patch.object(session, "offer_high_refresh", return_value=accepted))

                def change(output, mode, flags):
                    self.assertEqual(mode.DisplayFrequency, 165)
                    if flags == session.con.CDS_UPDATEREGISTRY:
                        self.assertIs(settings.load_preference(path.with_name("high-refresh.json"), {}).get("enabled"),
                                      True)
                    return 0

                configure = mocks.enter_context(patch.object(session.api, "ChangeDisplaySettingsEx", side_effect=change))
                self.assertIsNone(session.configure_physical_refresh("physical", "center", {}))
                self.assertIs(settings.load_preference(path.with_name("high-refresh.json"), {}).get("enabled"), accepted)
                offer.assert_called_once_with(physical, 165)
                self.assertEqual([call.args[2] for call in configure.call_args_list],
                                 [session.con.CDS_TEST, session.con.CDS_UPDATEREGISTRY]
                                 if accepted else [session.con.CDS_TEST])

    def test_declined_high_refresh_is_skipped_on_later_launches(self):
        with TemporaryDirectory() as folder, patch.object(settings, "PATH", Path(folder) / "monitors.json"):
            settings.save({"enabled": False}, destination=settings.PATH.with_name("high-refresh.json"))
            with patch.object(session.api, "EnumDisplaySettings") as enum:
                self.assertIsNone(session.configure_physical_refresh("physical", "center", {}))
                enum.assert_not_called()

    def test_rejected_high_refresh_replays_original_mode(self):
        physical = SimpleNamespace(DisplayFrequency=120)
        candidate = SimpleNamespace(DisplayFrequency=120)
        with patch.object(settings, "load_preference", return_value={"enabled": True}), \
                patch.object(session, "higher_physical_refresh", return_value=165), \
                patch.object(session.api, "EnumDisplaySettings", side_effect=[physical, candidate, physical, physical]), \
                patch.object(session.api, "ChangeDisplaySettingsEx", side_effect=[0, 1, 0]) as change:
            self.assertEqual(session.configure_physical_refresh("physical", "center", {}),
                             "Windows declined the requested 165 Hz physical refresh rate.")
            self.assertEqual(change.call_args.args, ("physical", physical, session.con.CDS_UPDATEREGISTRY))

    def test_early_controls_exit_stops_projector_before_waiting_for_exit(self):
        tracker = Mock()
        tracker.poll.return_value = 0
        child = Mock()
        child.poll.return_value = None

        def wait(timeout=None):
            if child.poll() is None:
                self.assertEqual(timeout, 5, "A live renderer must only receive a bounded wait")
                raise session.subprocess.TimeoutExpired("projector", timeout)
            return child.poll()

        child.wait.side_effect = wait
        child.kill.side_effect = lambda: setattr(child.poll, "return_value", 0xffffffff)
        with TemporaryDirectory() as folder, ExitStack() as mocks:
            mocks.enter_context(patch.object(settings, "PATH", Path(folder) / "monitors.json"))
            mocks.enter_context(patch.object(session.subprocess, "Popen", side_effect=[tracker, child]))
            mocks.enter_context(patch.object(session.tk.Tk, "mainloop"))
            mocks.enter_context(patch.object(session.gui, "FindWindow", return_value=0))
            result = session.run_preview({"Center": "DISPLAY1"}, "physical",
                                         settings=settings.defaults(("Center",)))
            self.assertIsNone(result)
        child.terminate.assert_called_once_with()
        child.kill.assert_called_once_with()
        tracker.wait.assert_called_once_with(timeout=5)

    def test_projector_shutdown_kills_a_child_that_ignores_close(self):
        child, close = Mock(), Mock()
        child.poll.return_value = None
        child.wait.side_effect = [session.subprocess.TimeoutExpired("projector", 5), 0]
        session._stop_projector(child, close)
        close.assert_called_once_with()
        self.assertEqual(child.wait.call_args_list[0].kwargs, {"timeout": 5})
        child.kill.assert_called_once_with()
        self.assertEqual(child.wait.call_count, 2)

    def test_display_recovery_exit_restarts_only_when_workspace_is_still_requested(self):
        for stopping in (False, True):
            with self.subTest(stopping=stopping), TemporaryDirectory() as folder, ExitStack() as mocks:
                stop = session.win32event.CreateEvent(None, True, stopping, None)
                mocks.callback(stop.Close)
                tracker, child = Mock(), Mock()
                tracker.poll.return_value = 0
                child.poll.return_value = child.wait.return_value = session.PROJECTOR_RESTART_EXIT_CODE
                mocks.enter_context(patch.object(settings, "PATH", Path(folder) / "monitors.json"))
                mocks.enter_context(patch.object(session.subprocess, "Popen", side_effect=[tracker, child]))
                mocks.enter_context(patch.object(session.gui, "FindWindow", return_value=0))
                stable = mocks.enter_context(patch.object(session, "wait_for_stable_displays", return_value=True))
                result = session.run_preview({"Center": "DISPLAY1"}, "physical",
                                             settings=settings.defaults(("Center",)), stop_event=stop)
                self.assertEqual(stable.call_count, int(not stopping))
                self.assertEqual(result, None if stopping else "recover-display")
                tracker.wait.assert_called_once_with(timeout=5)

    def test_primary_switch_translates_all_windows_coordinates_without_changing_layout(self):
        panes = settings.defaults()
        devices = {role: role.lower() for role in settings.ROLES}
        rects = {"Center": (0, 0, 1920, 1080), "Right": (1920, -300, 3840, 780),
                 "Left": (-1920, 0, 0, 1080)}
        modes = {(pane["width"], pane["height"]): (60,) for pane in panes.values()}
        with patch.object(session, "native_rects", return_value=rects), \
             patch.object(settings, "load_preference", return_value={}), \
             patch.object(session.api, "EnumDisplaySettings", side_effect=lambda *_: SimpleNamespace(DisplayFrequency=60)), \
             patch.object(session, "available_modes", return_value=modes), \
             patch.object(session, "displays", return_value={}), patch.object(session, "commit"), \
             patch.object(session, "stage") as stage:
            for enabled in (True, False):
                stage.reset_mock()
                expected = session.apply_layout("physical", devices, panes, physical_primary=enabled)
                calls = [call.args for call in stage.call_args_list]
                self.assertEqual([name for name, _, primary in calls if primary], ["physical" if enabled else "center"])
                self.assertTrue(calls[0][2])
                positions = {name: (mode.Position_x, mode.Position_y) for name, mode, _ in calls}
                self.assertEqual(positions["physical"], (0, 0) if enabled else (3840, -300))
                self.assertEqual(positions["center"], (-3840, 300) if enabled else (0, 0))
                self.assertEqual(expected["right"], (-1920, 0, 0, 1080) if enabled else rects["Right"])
                self.assertEqual(expected["left"], (-5760, 300, -3840, 1380) if enabled else rects["Left"])

    def test_primary_switch_saves_after_ready_and_rolls_back_on_failure(self):
        for failure in (None, "stage", "preview", "recover-display", "resume-workspace"):
            with self.subTest(failure=failure), TemporaryDirectory() as folder, ExitStack() as mocks:
                path = Path(folder) / "physical-primary.json"
                mocks.enter_context(patch.object(settings, "PATH", Path(folder) / "monitors.json"))
                mocks.enter_context(patch.object(settings, "load", return_value=settings.defaults(("Center",))))
                mocks.enter_context(patch.object(session, "virtual_groups", return_value={"key": ["center"]}))
                mocks.enter_context(patch.object(session, "configure_physical_refresh"))
                mocks.enter_context(patch.object(session, "projection_signature", return_value=None))
                configured = ({"Center": "center"}, {})
                configure = mocks.enter_context(patch.object(session, "configure", side_effect=[configured,
                    RuntimeError("stage failed") if failure == "stage" else configured, configured]))
                def preview(*args):
                    self.assertFalse(path.exists())
                    if configure.call_count == 1:
                        return "center-primary"
                    if configure.call_count == 2:
                        if failure in ("recover-display", "resume-workspace"):
                            return failure
                        if failure == "preview":
                            raise session.PreviewStartupError("no frame")
                        args[7]()
                    else:
                        self.assertIn("previous primary display", args[4])
                mocks.enter_context(patch.object(session, "run_preview", side_effect=preview))
                session.run_layout("physical", ["center"], roles=("Center",))
                self.assertEqual([call.kwargs["physical_primary"] for call in configure.call_args_list],
                                 [True, False, True] if failure else [True, False])
                self.assertEqual(settings.load_preference(path, True), failure is not None)

    def test_saved_physical_primary_can_fall_back_if_projector_cannot_start(self):
        with TemporaryDirectory() as folder, ExitStack() as mocks:
            path = Path(folder) / "physical-primary.json"
            settings.save(True, destination=path)
            mocks.enter_context(patch.object(settings, "PATH", Path(folder) / "monitors.json"))
            mocks.enter_context(patch.object(settings, "load", return_value=settings.defaults(("Center",))))
            mocks.enter_context(patch.object(session, "virtual_groups", return_value={"key": ["center"]}))
            mocks.enter_context(patch.object(session, "configure_physical_refresh"))
            mocks.enter_context(patch.object(session, "projection_signature", return_value=None))
            configure = mocks.enter_context(patch.object(session, "configure", return_value=({"Center": "center"}, {})))
            preview = mocks.enter_context(patch.object(session, "run_preview", side_effect=[session.PreviewStartupError(), None]))
            session.run_layout("physical", ["center"], roles=("Center",))
            self.assertEqual([call.kwargs["physical_primary"] for call in configure.call_args_list], [True, False])
            self.assertEqual(preview.call_args.args[6], "settings")
            self.assertTrue(settings.load_preference(path, False))

    def test_layout_checks_all_extra_outputs_before_detaching_with_one_scan(self):
        panes = settings.defaults(("Center",))
        for extra in (("spare1", "spare2"), ("spare1", "foreign"), ()):
            with self.subTest(extra=extra), ExitStack() as mocks:
                mocks.enter_context(patch.object(settings, "load_preference", return_value={}))
                mocks.enter_context(patch.object(session.api, "EnumDisplaySettings",
                                                 side_effect=lambda *_: SimpleNamespace(DisplayFrequency=60)))
                mocks.enter_context(patch.object(session, "available_modes", return_value={
                    (panes["Center"]["width"], panes["Center"]["height"]): (60,)}))
                mocks.enter_context(patch.object(session, "displays", return_value={
                    name: {} for name in ("physical", "center", *extra)}))
                scan = mocks.enter_context(patch.object(session, "virtual_groups", return_value={
                    "adapter": ["center", "spare1", "spare2"]}))
                detach = mocks.enter_context(patch.object(session, "detach"))
                stage = mocks.enter_context(patch.object(session, "stage"))
                commit = mocks.enter_context(patch.object(session, "commit"))
                if "foreign" in extra:
                    with self.assertRaisesRegex(RuntimeError, "Unexpected physical output"):
                        session.apply_layout("physical", {"Center": "center"}, panes)
                    detach.assert_not_called()
                    stage.assert_not_called()
                    commit.assert_not_called()
                else:
                    session.apply_layout("physical", {"Center": "center"}, panes)
                    self.assertEqual([call.args[0] for call in detach.call_args_list], list(extra))
                    commit.assert_called_once_with()
                self.assertEqual(scan.call_count, bool(extra))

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
                                self.assertEqual(settings.load_preference(section, ""), "Help & recovery")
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
                def navigate(label):
                    button = next(item for item in buttons(root) if str(item.cget("text")).startswith(label))
                    button.invoke()
                    root.update_idletasks()
                    return settings.load_preference(path.with_name("settings-section.json"), "")

                self.assertEqual(navigate("Options"), "General")
                self.assertEqual(navigate("Performance"), "Performance")
                self.assertEqual(navigate("<"), "General")
                self.assertEqual(navigate("Tracking"), "Tracking & input")
                self.assertEqual(navigate("Manual position"), "Manual viewer position")
                self.assertEqual(navigate("<"), "Tracking & input")
                self.assertEqual(navigate("Displays"), "Displays")
                self.assertEqual(navigate("Saved layouts"), "Saved layouts")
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
            mocks.enter_context(patch.object(settings, "DisplayMap"))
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
                ("Duplicate monitor", 3, False), ("Duplicate monitor", 3, True),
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
                mocks.enter_context(patch.object(settings, "DisplayMap"))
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

                def edit(*args, add_monitor, remove_monitor, duplicate_monitor, **kwargs):
                    if label == "Add monitor":
                        add_monitor(editor_panel)
                    elif label == "Duplicate monitor":
                        from preview import NEUTRAL
                        draft = {r: dict(pane) for r, pane in args[1].items()}
                        draft["Left"].update(scale=126, width=2560, height=1440, refresh_hz=120, curvature=15)
                        duplicate_monitor(editor_panel, draft, "Left", .70, NEUTRAL)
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
                self.assertIn("Apply the current layout" if label == "Duplicate monitor" else "Apply your layout first", message)
                if label == "Add monitor":
                    self.assertIn("could lower frame rates", message)
                self.assertEqual(editor_panel.prompt.call_args.kwargs["confirm"], label)
                panel.prompt.assert_not_called()
                if accepted:
                    child.terminate.assert_called_once()
                    candidate = settings.defaults(devices)
                    if label == "Add monitor":
                        candidate.update(settings.defaults(("Monitor 4",)))
                    elif label == "Duplicate monitor":
                        candidate, reopen = requested
                        self.assertEqual(reopen, "Monitor 4")
                        source, copy = candidate["Left"], candidate[reopen]
                        self.assertEqual(source["scale"], 126)
                        self.assertEqual(copy["frame_basis"], "Left")
                        self.assertNotEqual(copy["x"], source["x"])
                        for key in ("scale", "width", "height", "refresh_hz", "curvature"):
                            self.assertEqual(source[key], copy[key])
                        continue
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
                session.session()
                elevated.assert_not_called()
                run.assert_called_once_with("physical", ["c0","l0","r0"], False, None, roles=None, pending=None, notice=None)
                restore.assert_called_once_with(session, [], retain_record=False)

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
