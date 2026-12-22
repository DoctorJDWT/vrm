"""Fullscreen windows must round-trip between physical and virtual monitor bounds."""
import unittest
from unittest.mock import patch

import desktop_session as session


class FullscreenPlacement(unittest.TestCase):
    def test_repeated_topology_changes_preserve_full_monitor_size(self):
        original = (0, 0, 7680, 4320)
        center = (0, 0, 3840, 2160)
        current = {"physical": {"Monitor": original, "Flags": 0},
                   "center": {"Monitor": center, "Flags": 1}}
        windows = [(42, 17, "panel", "physical")]
        rect = original

        def move(hwnd, after, x, y, width, height, flags):
            nonlocal rect
            self.assertTrue(flags & session.con.SWP_NOACTIVATE)
            rect = (x, y, x+width, y+height)

        with patch.object(session, "displays", return_value=current), \
             patch.object(session, "virtual_groups", return_value={"adapter": ["center"]}), \
             patch.object(session.recovery, "monitor_id", side_effect=lambda n: "panel" if n == "physical" else n), \
             patch.object(session.gui, "IsWindow", return_value=True), \
             patch.object(session.gui, "IsIconic", return_value=False), \
             patch.object(session.gui, "GetWindowLong", return_value=session.con.WS_POPUP), \
             patch.object(session.gui, "GetWindowRect", side_effect=lambda _: rect), \
             patch.object(session.gui, "SetWindowPos", side_effect=move) as moved, \
             patch.object(session.win32process, "GetWindowThreadProcessId", return_value=(1, 17)) as owner, \
             patch.object(session.api, "MonitorFromWindow", return_value=1), \
             patch.object(session.api, "GetMonitorInfo", return_value={"Device": "physical", "Monitor": original}):
            for _ in range(3):
                session.restore_fullscreen_windows(windows, virtual_workspace=True)
                self.assertEqual(rect, center)
                session.restore_fullscreen_windows(windows)
                self.assertEqual(rect, original)
            current["physical"]["Flags"] = 1
            current["center"] = {"Flags": 0, "Monitor": (-3840, 0, 0, 2160)}
            session.restore_fullscreen_windows(windows, virtual_workspace=True, center_device="center")
            self.assertEqual(rect, current["center"]["Monitor"])
            owner.return_value = (1, 99)
            session.restore_fullscreen_windows(windows, virtual_workspace=True)
            self.assertEqual(moved.call_count, 7)
