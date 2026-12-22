"""Exercise the delivery verifier without connecting monitors or moving the pointer."""
from contextlib import ExitStack, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import verify
import center_selection


class ProducerActivation(unittest.TestCase):
    def test_repositions_the_owned_producer_before_accepting_foreground(self):
        display = r"\\.\DISPLAY97"
        with (patch.dict(verify.os.environ, VRM_BENCH_SIX_STANDARD="1"),
              patch.object(verify, "win32api") as api, patch.object(verify, "win32gui") as gui,
              patch.object(verify, "win32process") as processes, patch.object(verify.time, "sleep")):
            processes.GetWindowThreadProcessId.return_value = (2, 11)
            gui.EnumWindows.side_effect = lambda callback, arg: callback(19, arg)
            gui.GetWindowText.return_value = verify.TITLE
            gui.GetForegroundWindow.return_value = gui.GetAncestor.return_value = 19
            origin = [100, 100]
            gui.ClientToScreen.side_effect = lambda hwnd, point: (origin[0] + point[0], origin[1] + point[1])
            def move(hwnd, order, x, y, *args):
                if (x, y) != (0, 0):
                    origin[:] = [x, y]
            gui.SetWindowPos.side_effect = move
            api.MonitorFromPoint.side_effect = [1, 2]
            api.EnumDisplayMonitors.return_value = [(2, None, None)]
            api.GetMonitorInfo.side_effect = lambda h: {
                "Device": display if h == 2 else "primary", "Monitor": (-1080, 0, 0, 1920)}
            gui.GetClientRect.return_value = (0, 0, 980, 960)
            verify.show_benchmark(SimpleNamespace(pid=11), display)
            gui.SetWindowPos.assert_any_call(19, verify.win32con.HWND_TOPMOST, -980, 100, 0, 0,
                                             verify.win32con.SWP_NOSIZE | verify.win32con.SWP_NOACTIVATE)
            api.mouse_event.assert_not_called()

    def test_corrects_same_monitor_origin_before_accepting_foreground(self):
        display = r"\\.\DISPLAY97"
        with (patch.dict(verify.os.environ, VRM_BENCH_SIX_STANDARD="1"),
              patch.object(verify, "win32api") as api, patch.object(verify, "win32gui") as gui,
              patch.object(verify, "win32process") as processes, patch.object(verify.time, "sleep")):
            processes.GetWindowThreadProcessId.return_value = (2, 11)
            gui.EnumWindows.side_effect = lambda callback, arg: callback(19, arg)
            gui.GetWindowText.return_value = verify.TITLE
            gui.GetForegroundWindow.return_value = gui.GetAncestor.return_value = 19
            origin = [300, 200]
            gui.ClientToScreen.side_effect = lambda hwnd, point: (origin[0]+point[0], origin[1]+point[1])
            def move(hwnd, order, x, y, *args):
                if (x, y) != (0, 0):
                    origin[:] = [x, y]
            gui.SetWindowPos.side_effect = move
            api.MonitorFromPoint.return_value = 1
            api.EnumDisplayMonitors.return_value = [(1, None, None)]
            api.GetMonitorInfo.return_value = {"Device": display, "Monitor": (0, 0, 1080, 1080)}
            gui.GetClientRect.return_value = (0, 0, 980, 600)
            verify.show_benchmark(SimpleNamespace(pid=11), display)
            self.assertEqual(origin, [100, 100])
            api.mouse_event.assert_not_called()

    def test_retries_a_point_in_a_display_gap_then_clicks_only_verified_producer(self):
        hwnd = 19
        point = (116, 116)
        display = r"\\.\DISPLAY97"
        foreground = [31]
        clicks = []

        def click(event, x, y):
            clicks.append(event)
            if event == verify.win32con.MOUSEEVENTF_LEFTUP:
                foreground[0] = hwnd

        with ExitStack() as mocks:
            api = mocks.enter_context(patch.object(verify, "win32api"))
            gui = mocks.enter_context(patch.object(verify, "win32gui"))
            threads = mocks.enter_context(patch.object(verify, "win32process"))
            mocks.enter_context(patch.object(verify.time, "sleep"))
            threads.GetWindowThreadProcessId.return_value = (2, 11)
            gui.EnumWindows.side_effect = lambda callback, arg: callback(hwnd, arg)
            gui.GetWindowText.return_value = verify.TITLE
            gui.GetForegroundWindow.side_effect = lambda: foreground[0]
            gui.ClientToScreen.return_value = point
            gui.WindowFromPoint.return_value = gui.GetAncestor.return_value = hwnd
            api.MonitorFromPoint.side_effect = [None, 7, 7, 7]
            api.GetMonitorInfo.return_value = {"Device": display}
            api.GetCursorPos.side_effect = [(0, 0), point]
            api.mouse_event.side_effect = click
            verify.show_benchmark(SimpleNamespace(pid=11), display)
            self.assertTrue(all(call.args == (7,) for call in api.GetMonitorInfo.call_args_list))
            self.assertEqual(api.GetCursorPos.call_count, 2)
            self.assertEqual(clicks, [verify.win32con.MOUSEEVENTF_LEFTDOWN, verify.win32con.MOUSEEVENTF_LEFTUP])


class CenterFloor(unittest.TestCase):
    def test_wait_diagnostics_clip_both_interval_boundaries(self):
        with redirect_stdout(StringIO()) as output:
            center_selection.report_waits([
                ("slot", 50, 130, 1, 1), ("slot", 180, 250, 258, 0),
                ("capture", 130, 160, 1, 1), ("capture", 0, 100, 1, 0)], 100, 200, 1000)
        self.assertIn("slot waits: 2, total 50.00 ms, longest overlap 30.00 ms; timeouts 1", output.getvalue())
        self.assertIn("capture waits: 1, total 30.00 ms", output.getvalue())

    def test_dxgi_requires_matching_refresh_and_uninterrupted_present_ids(self):
        rows = ["10,1,0,0,0,0,11,0", "20,2,1,8,9,85,21,0", "30,3,2,10,10,95,31,0",
                "40,4,3,11,11,105,41,-1", "50,5,3,12,12,115,51,0"]
        times = center_selection.dxgi_present_times("\n".join("DXGI present: " + r for r in rows))
        self.assertEqual(times, {20: (0, 10, 95)})

    def test_desktop_gap_is_distinguished_from_matching_dxgi_interval(self):
        log = ("Output desktop gap QPC: 100,196; frequency 1000.\n"
               "Output gap frames: IDs 1,2; source submit QPC 80,90;")
        with redirect_stdout(StringIO()) as output:
            center_selection.report_marker_gaps(log, {1: [92], 2: [102]}, 1000,
                                               {92: (0, 10, 100), 102: (0, 12, 112)})
        self.assertIn("2 refreshes apart (12.00 ms", output.getvalue())
        self.assertIn("DXGI interval: +84.00 ms", output.getvalue())

    def test_marker_gaps_match_ids_in_the_frame_lifetime(self):
        log = ("Output desktop gap QPC: 100,165; frequency 1000.\n"
               "Output gap frames: IDs 65535,0; source submit QPC 80,90;")
        with redirect_stdout(StringIO()) as output:
            center_selection.report_marker_gaps(log, {65535: [1, 92], 0: [2, 120]}, 1000)
        self.assertIn("source submissions 10.00 ms apart, projector submissions 28.00 ms apart", output.getvalue())
        self.assertIn("projector-to-desktop latency +37.00 ms", output.getvalue())
        with redirect_stdout(StringIO()) as output:
            center_selection.report_marker_gaps(log, {65535: [91, 92], 0: [120]}, 1000)
        self.assertIn("ambiguous", output.getvalue())

    def test_stage_gap_uses_only_events_inside_the_output_window(self):
        self.assertEqual(center_selection.interval_summary([0, 100, 120, 170, 200, 500], 100, 200, 1000),
                         "3 events, longest internal gap 50.00 ms")

    def test_replay_scores_unrounded_qpc_rate_at_floor(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "six-projector.log").write_text(
                "Center frame trace: qpc_hz=10000\nCenter frame: 0,1,1,0,single,0\n"
                "Center frame: 30000,2,1,0,single,0\nCenter submit: 10000,1\n")
            (folder / "six-verification.log").write_text(
                "Round 1:\nCenter source QPC: 0,30000\n"
                "Center desktop window: 0,10001,150,0,0,0,0\n"
                "Center desktop window: 10001,20001,150,0,0,0,0\n")
            with redirect_stdout(StringIO()) as result:
                center_selection.report(folder, 150)
            self.assertIn("1 of 2 clean windows below 150 FPS", result.getvalue())

    def test_coalesced_updates_still_allow_an_observed_lower_bound(self):
        self.assertEqual(verify.score_center_floor([(151.8, 1, 150, 2, 0, 0)], True, 150), "met")

    def test_below_floor_without_observer_loss(self):
        self.assertEqual(verify.score_center_floor([(149, 1, 149, 0, 0, 0)], True, 150), "below")

    def test_below_floor_with_observer_loss_is_inconclusive(self):
        self.assertEqual(verify.score_center_floor([(149, 1, 149, 1, 0, 0)], True, 150), "inconclusive")

    def test_missing_or_invalid_coverage_is_inconclusive(self):
        for rows, complete in (([], True), ([(152, 0, 152, 0, 0, 1)], True), ([(152, 0, 152, 0, 0, 0)], False)):
            with self.subTest(rows=rows, complete=complete):
                self.assertEqual(verify.score_center_floor(rows, complete, 150), "inconclusive")


class FivePaneVerification(unittest.TestCase):
    def run_measurement(self, invalid=0, source_only=False, projector_intervals=60, last_side_skips=0):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as mocks:
            log = Path(directory) / "projector.log"
            log.write_text("")
            real_popen = subprocess.Popen
            calls = []

            def child(argv, **kwargs):
                calls.append(argv)
                self.assertNotEqual(kwargs["stdout"], subprocess.PIPE)
                if "--observe-output" in argv:
                    self.assertEqual(argv[3:], ["--observe-output", "12", "100", "101",
                                                "13", "200", "201", "14", "300", "301",
                                                "15", "400", "401", "16", "500", "501"])
                    log.write_text(("Motion verification: 165.0 unique IDs/s, 0 skipped IDs, longest gap "
                                    "6.1 ms, 0 readback misses\n") * projector_intervals)
                    lines = [f"{role} observation: {hz} unique IDs/s, {last_side_skips if role == 'Side 4' else 0} skipped IDs, 165 valid samples, "
                             f"0 accumulated updates, 0 readback misses, {invalid} invalid samples, longest gap 7.0 ms."
                             for role, hz in (("Output",165),("Side 1",60),("Side 2",60),
                                              ("Side 3",60),("Side 4",60))]
                    text, repeat = "\n".join(lines) + "\n", 60
                else:
                    hz = 165 if argv[1] == "12" else 60
                    text, repeat = " " * 100 + f" {hz} source presents/s\n", 85
                # Generate enough output to fill a Windows pipe on each child.
                return real_popen([sys.executable, "-c", "import sys;sys.stdout.write(sys.argv[1]*int(sys.argv[2]))",
                                   text, str(repeat)], **kwargs)

            for obj, name, value in (
                # The real window is ready before scoring starts. Our producers
                # emit their entire synthetic measurement immediately at startup.
                (verify.subprocess, "Popen", child), (verify, "show_benchmark", lambda process, _: process.wait(timeout=15)),
                (verify.time, "sleep", lambda *_: None), (verify.win32api, "GetCursorPos", lambda: (0,0)),
                (verify.win32api, "SetCursorPos", lambda *_: None),
                (verify.win32gui, "GetForegroundWindow", lambda: 0),
                (verify.win32api, "EnumDisplayMonitors", lambda: [(1,None,None)]),
                (verify.win32api, "GetMonitorInfo", lambda _: {"Device":"DISPLAY12","Monitor":(0,0,1920,1080)}),
                (verify.win32api, "EnumDisplaySettings", lambda display,_: SimpleNamespace(DisplayFrequency=165 if display in ("DISPLAY12","DISPLAY3") else 60)),
            ):
                mocks.enter_context(patch.object(obj, name, value))
            passed = verify.measure(log, 60, "DISPLAY12", "DISPLAY3", ["DISPLAY13","DISPLAY14","DISPLAY15","DISPLAY16"],
                                    False, None, pane_points=["100","101","200","201","300","301","400","401","500","501"],
                                    source_only=source_only)
            self.assertEqual(len(calls), 5 if source_only else 6)
            retained = list(directory_path for directory_path in Path(directory).glob("projector-children/round-*"))
            self.assertEqual(len(retained), 1)
            self.assertEqual(len(list(retained[0].glob("child-*.log"))), len(calls))
            return passed

    def test_single_sampler_and_full_child_logs(self):
        self.assertTrue(self.run_measurement())

    def test_observer_disabled_control(self):
        self.assertTrue(self.run_measurement(source_only=True))

    def test_skipped_frames_on_fifth_monitor_fail_the_round(self):
        self.assertFalse(self.run_measurement(last_side_skips=1))

    def test_partial_projector_log_is_inconclusive(self):
        with self.assertRaisesRegex(RuntimeError, "Insufficient reporting intervals"):
            self.run_measurement(projector_intervals=32)

    def test_occlusion_is_inconclusive(self):
        with self.assertRaisesRegex(RuntimeError, "incomplete coverage"):
            self.run_measurement(invalid=1)
