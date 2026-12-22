"""Installed qualification entry point with a real verifier and simulated displays."""
from contextlib import ExitStack
import os
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import desktop_session as session
import recovery
import workspace


def run_test_session(directory, interrupted):
    # Main, launch, session teardown, run_layout, Tk polling, and the verifier
    # subprocess all run normally. Only the workstation-facing calls are replaced.
    launch = session.launch
    popen = subprocess.Popen
    projector = Mock(pid=123)
    projector.poll.return_value = None
    projector.wait.return_value = 0
    hosts = {"base": ["DISPLAY2"], "left": ["DISPLAY3"], "right": ["DISPLAY4"]}
    devices = dict(zip(session.ms.ROLES, ["DISPLAY2", "DISPLAY3", "DISPLAY4"]))
    display_mode = SimpleNamespace(PelsWidth=1920, PelsHeight=1080, DisplayFrequency=60)

    def start(command, **kwargs):
        if "--stream-pose" in command:
            return Mock()
        if "--tracked" in command:
            return projector
        assert Path(command[2]).samefile(directory / "verify.py")
        verifier = popen(command, **kwargs)
        if interrupted:
            projector.poll.return_value = 0
        return verifier

    with ExitStack() as stack:
        def replace(owner, name, **kwargs):
            return stack.enter_context(patch.object(owner, name, **kwargs))

        replace(session, "launch", side_effect=lambda _setup, *, adapter_session: launch())
        replace(recovery, "MUTEX", new=f"Local\\VRMQualificationTest-{os.getpid()}")
        replace(recovery, "STOP", new=recovery.MUTEX + "-stop")
        replace(recovery, "write")
        replace(recovery, "restore", side_effect=lambda _, windows=None, **kwargs:
                (directory / "restored").touch() if windows is not None else None)
        replace(session, "virtual_groups", return_value=hosts)
        replace(session, "persistent_groups", return_value=["left", "right"])
        replace(session, "displays", return_value={"physical": {"Flags": 1, "Monitor": (0, 0, 1920, 1080)}})
        replace(session.api, "EnumDisplaySettings", return_value=display_mode)
        replace(session.api, "GetCursorPos", return_value=(0, 0))
        replace(session, "snapshot_windows", return_value=[])
        replace(session, "configure", return_value=(devices, {}))
        replace(session.gui, "FindWindow", return_value=1)
        replace(session.win32process, "GetWindowThreadProcessId", return_value=(0, projector.pid))
        replace(session.gui, "PostMessage", side_effect=lambda *_: setattr(projector.poll, "return_value", 0))
        replace(session.subprocess, "Popen", side_effect=start)
        sys.argv = [workspace.__file__, "--qualify", str(directory), "60"]
        runpy.run_path(workspace.__file__, run_name="__main__")


class InstalledQualification(unittest.TestCase):
    def test_verdict_survives_session_exit(self):
        for code, script in ((0, "raise SystemExit(0)"), (7, "raise SystemExit(7)"),
                             (1, "import time; time.sleep(1)")):
            with self.subTest(code=code), TemporaryDirectory() as folder:
                directory = Path(folder)
                (directory / "verify.py").write_text(script)
                result = subprocess.run([sys.executable, "-EB", __file__, folder, str(code == 1)],
                                        env={**os.environ, "LOCALAPPDATA": folder},
                                        capture_output=True, text=True, timeout=30)
                log = (directory / "VRM/workspace.log").read_text(encoding="utf-8")
                self.assertEqual(result.returncode, code, log)
                self.assertIn("interrupted" if code == 1 else f"Verification exit {code}.", log)
                self.assertTrue((directory / "restored").exists())


if __name__ == "__main__":
    run_test_session(Path(sys.argv[1]), sys.argv[2] == "True")
