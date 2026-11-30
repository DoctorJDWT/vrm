from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

import desktop_session as session
import monitor_settings as settings
import recovery
import workspace


class ReleaseRecovery(unittest.TestCase):
    def setUp(self):
        self.mocks = ExitStack()
        self.addCleanup(self.mocks.close)
        self.folder = Path(self.mocks.enter_context(TemporaryDirectory()))
        self.path = self.folder / "recovery.json"
        self.mocks.enter_context(patch.object(recovery, "PATH", self.path))
        self.login = self.mocks.enter_context(patch.object(recovery, "login_recovery"))
        self.mocks.enter_context(patch.object(recovery, "monitor_id", return_value="monitor-interface"))
        self.watch = self.mocks.enter_context(patch.object(recovery.subprocess, "Popen"))
        self.physical = SimpleNamespace(**dict.fromkeys(recovery.MODE_FIELDS, 0))
        self.physical.PelsWidth, self.physical.PelsHeight = 1920, 1080

    def snapshot(self):
        recovery.write("DISPLAY1", {"base-key": ["old-source"]}, self.physical, (400, 200))
        self.assertEqual(self.watch.call_args.args[0][-1], json.loads(self.path.read_text())["id"])

    def fake_session(self, initial):
        fake = Mock()
        fake.adapters.return_value = [
            SimpleNamespace(DeviceName=name, DeviceKey=key + r"\0000", DeviceString=kind)
            for name, key, kind in (("new-source", "base-key", "Virtual Display Driver"),
                                    ("new-center", "owned-key", "Virtual Display Driver"),
                                    ("DISPLAY7", "physical", "Physical GPU"))]
        fake.virtual_groups.side_effect = session.virtual_groups
        fake.persistent_groups.side_effect = lambda groups, slots=(): ["owned-key"] if slots else []
        fake.displays.side_effect = [initial, {"DISPLAY7": {"Flags": 1}}]
        self.mocks.enter_context(patch.object(recovery.win32api, "EnumDisplaySettings",
                                              side_effect=lambda name, index: self.physical if index == -1 else SimpleNamespace()))
        return fake

    def test_recovery_resolves_renumbered_outputs_and_newly_provisioned_center(self):
        self.snapshot()
        fake = self.fake_session({"DISPLAY7": {}, "new-source": {}, "new-center": {}})
        with patch.object(session, "adapters", side_effect=AssertionError("Repeated adapter scan")):
            recovery.restore(fake)
        fake.adapters.assert_called_once_with()
        output, mode, sources, _, cursor = fake.restore_session.call_args.args
        self.assertEqual((output, mode.PelsWidth, mode.PelsHeight, cursor), ("DISPLAY7", 1920, 1080, (400, 200)))
        self.assertEqual(set(sources), {"new-source", "new-center"})
        self.assertFalse(self.path.exists())

    def test_foreign_monitor_and_failed_commit_keep_snapshot(self):
        self.snapshot()
        fake = self.fake_session({"DISPLAY7": {}, "unrelated": {}})
        with self.assertRaisesRegex(RuntimeError, "additional display"):
            recovery.restore(fake)
        fake.restore_session.assert_not_called()
        fake = self.fake_session({"DISPLAY7": {}})
        fake.restore_session.side_effect = RuntimeError("commit failed")
        with self.assertRaisesRegex(RuntimeError, "commit failed"):
            recovery.restore(fake)
        self.assertTrue(self.path.is_file())

    def test_failed_login_rearms_recovery_and_successful_retry_clears_it(self):
        self.snapshot()
        self.login.reset_mock()
        isolated = "Local\\VRMLoginTest-" + uuid.uuid4().hex
        self.mocks.enter_context(patch.object(recovery, "MUTEX", isolated))
        self.mocks.enter_context(patch.object(recovery, "STOP", isolated + "-stop"))
        self.mocks.enter_context(patch.object(sys, "argv", [session.__file__, "--recover-pending"]))
        fake = self.fake_session({"DISPLAY7": {"Flags": 1}})
        adapters = self.mocks.enter_context(patch.object(session, "adapters", side_effect=[[], fake.adapters()]))
        for name in ("virtual_groups", "persistent_groups", "displays", "restore_session"):
            self.mocks.enter_context(patch.object(session, name, getattr(fake, name)))
        with self.assertRaisesRegex(RuntimeError, "Reconnect"):
            session.launch()
        self.assertTrue(self.path.exists())
        self.login.assert_called_once_with(True)
        session.launch()
        self.assertEqual(adapters.call_count, 2)
        self.login.assert_called_with(False)
        self.assertFalse(self.path.exists())

    def test_invalid_saved_profile_starts_with_defaults_and_preserves_file(self):
        profile = self.folder / "monitors.json"
        for invalid in ("{", "[]", '{"Center":{"scale":1000}}'):
            with self.subTest(invalid=invalid), patch.object(settings, "PATH", profile), \
                 patch.object(session, "virtual_groups", return_value={"key": ["v"]}), \
                 patch.object(session, "configure", return_value=({"Center": "v"}, {})), \
                 patch.object(session, "run_preview", return_value=None) as preview:
                profile.write_text(invalid)
                session.run_layout("p", ["v"])
                self.assertEqual(preview.call_args.args[3], settings.defaults())
                self.assertIn("could not be loaded", preview.call_args.args[4])
                self.assertEqual(profile.read_text(), invalid)

    def test_same_monitor_failed_mode_change_restores_last_good_mode(self):
        initial = settings.defaults()
        changed = settings.defaults()
        changed["Center"]["refresh_hz"] = 120
        with patch.object(session, "virtual_groups", return_value={"key": ["v"]}), \
             patch.object(settings, "load", return_value=initial), patch.object(settings, "save") as save, \
             patch.object(session, "configure", return_value=({"Center": "v"}, {})) as configure, \
             patch.object(session, "run_preview", side_effect=[(changed, False), session.PreviewStartupError(), None]):
            session.run_layout("p", ["v"])
            self.assertEqual([call.args[2] for call in configure.call_args_list], [initial, changed, initial])
            save.assert_not_called()

    def test_six_monitor_layout_uses_one_output_per_adapter(self):
        roles = settings.ALL_ROLES[:6]
        groups = {f"adapter-{i}": [f"first-{i}", f"spare-{i}"] for i in range(len(roles))}
        heads = [outputs[0] for outputs in groups.values()]
        profile = settings.defaults(roles)
        with patch.object(session, "virtual_groups", return_value=groups), \
             patch.object(settings, "load", return_value=profile), \
             patch.object(session, "configure", return_value=({r: h for r, h in zip(roles, heads)}, {})) as configure, \
             patch.object(session, "run_preview", return_value=None):
            session.run_layout("physical", heads)
        self.assertEqual(configure.call_args.args[1], dict(zip(roles, ((key, 0) for key in groups))))

class Watchdog(unittest.TestCase):
    def test_killed_host_releases_mutex_and_only_its_own_journal_is_restored(self):
        # Real Windows process termination, mutex abandonment and watchdog wait.
        # Replace display/RunOnce calls and keep the journal in a temporary directory.
        mutex = "Local\\VRMWatchTest-" + uuid.uuid4().hex
        owner = ("import os,sys,win32event; "
                 "mutex=win32event.CreateMutex(None, True, sys.argv[1]); "
                 "print(os.getpid(),flush=True); sys.stdin.read()")
        for superseded in (False, True):
            with self.subTest(superseded=superseded), ExitStack() as stack:
                journal = Path(stack.enter_context(TemporaryDirectory())) / "recovery.json"
                stack.enter_context(patch.object(recovery, "PATH", journal))
                stack.enter_context(patch.object(recovery, "MUTEX", mutex))
                stack.enter_context(patch.object(recovery, "STOP", mutex + "-stop"))
                mode = SimpleNamespace(**dict.fromkeys(recovery.MODE_FIELDS, 0))
                mode.PelsWidth, mode.PelsHeight = 1920, 1080
                stack.enter_context(patch.object(recovery, "monitor_id", return_value="panel-id"))
                stack.enter_context(patch.object(recovery, "login_recovery"))
                with patch.object(subprocess, "Popen"):
                    recovery.write("physical", {"vdd": ["old"]}, mode, (100, 200))
                record_id = json.loads(journal.read_text())["id"]
                stack.enter_context(patch.object(session, "adapters", return_value=[
                    SimpleNamespace(DeviceName="physical"), SimpleNamespace(DeviceName="virtual")]))
                stack.enter_context(patch.object(session, "virtual_groups", return_value={"vdd": ["virtual"]}))
                stack.enter_context(patch.object(session, "persistent_groups", return_value=[]))
                stack.enter_context(patch.object(session, "displays", side_effect=[
                    {"physical": {"Flags": 0}, "virtual": {"Flags": 1}}, {"physical": {"Flags": 1}}]))
                stack.enter_context(patch.object(session.api, "EnumDisplaySettings",
                                                 side_effect=lambda name, index: mode if index == -1 else SimpleNamespace()))
                restore = stack.enter_context(patch.object(session, "restore_session"))
                with ThreadPoolExecutor(max_workers=1) as workers, subprocess.Popen(
                        [sys.executable, "-B", "-c", owner, mutex], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        text=True, creationflags=subprocess.CREATE_NO_WINDOW) as host:
                    # A Windows venv may spawn a redirector above the interpreter.
                    # Watch and terminate the actual owner, as recovery.write does.
                    owner_pid = int(host.stdout.readline())
                    try:
                        stack.enter_context(patch.object(sys, "argv", [session.__file__, "--watch", str(owner_pid), record_id]))
                        wait_started = threading.Event()
                        wait = recovery.wait_for_host

                        def wait_for_host(pid):
                            wait_started.set()
                            wait(pid)

                        stack.enter_context(patch.object(recovery, "wait_for_host", side_effect=wait_for_host))
                        worker = workers.submit(session.launch)
                        self.assertTrue(wait_started.wait(5))
                        self.assertFalse(worker.done())
                        restore.assert_not_called()
                        if superseded:
                            newer = json.loads(journal.read_text())
                            newer["id"] = uuid.uuid4().hex
                            journal.write_text(json.dumps(newer))
                    finally:
                        os.kill(owner_pid, signal.SIGTERM)
                        host.wait(timeout=5)
                    worker.result(timeout=5)
                if superseded:
                    restore.assert_not_called()
                    self.assertEqual(json.loads(journal.read_text())["id"], newer["id"])
                else:
                    self.assertFalse(journal.exists())
                    output, restored_mode, sources, _, pointer = restore.call_args.args
                    self.assertEqual((output, restored_mode.PelsWidth, set(sources), pointer),
                                     ("physical", 1920, {"virtual"}, (100, 200)))


class FirstRun(unittest.TestCase):
    def preflight(self, groups):
        mocks = ExitStack()
        self.addCleanup(mocks.close)
        mocks.enter_context(patch.object(session, "displays", return_value={"physical": {}}))
        self.groups = mocks.enter_context(patch.object(session, "virtual_groups", return_value=groups))
        mocks.enter_context(patch.object(session, "persistent_groups", side_effect=lambda groups: [k for k in groups if k != "original"]))
        mocks.enter_context(patch.object(session.api, "EnumDisplaySettings"))
        mocks.enter_context(patch.object(session.api, "GetCursorPos"))
        self.camera = mocks.enter_context(patch.object(workspace.subprocess, "run", return_value=SimpleNamespace(returncode=0)))
        self.journal = mocks.enter_context(patch.object(recovery, "write"))
        self.restore = mocks.enter_context(patch.object(recovery, "restore"))
        self.elevate = mocks.enter_context(patch.object(workspace.shell, "ShellExecuteEx"))

    def test_camera_failure_precedes_elevation_and_topology_changes(self):
        self.preflight({})
        self.camera.return_value.returncode = 1
        with self.assertRaisesRegex(RuntimeError, "camera"):
            workspace.first_run()
        self.journal.assert_not_called()
        self.elevate.assert_not_called()

    def test_ready_first_run_can_reuse_one_output_per_adapter(self):
        self.preflight({name: [name] for name in ("original", "left", "right", "four", "five", "six")})
        workspace.first_run()
        self.assertEqual(self.camera.call_args.args[0][-1], "verify-sides")
        self.elevate.assert_not_called()
        self.journal.assert_not_called()

    def test_enumerated_adapter_requiring_restart_leaves_desktop_alone(self):
        self.preflight({name: [name] for name in ("original", "left", "right", "four", "five", "six")})
        self.camera.side_effect = [SimpleNamespace(returncode=0), SimpleNamespace(returncode=3010)]
        with self.assertRaisesRegex(RuntimeError, "restart"):
            workspace.first_run()
        self.elevate.assert_not_called()
        self.journal.assert_not_called()

    def test_driver_binding_requiring_restart_runs_recovery(self):
        self.preflight({"original": ["v"]})
        self.elevate.return_value = {"hProcess": Mock()}
        with patch.object(workspace.win32event, "WaitForSingleObject"), \
             patch.object(workspace.win32process, "GetExitCodeProcess", return_value=3010), \
             self.assertRaisesRegex(RuntimeError, "restart"):
            workspace.first_run()
        self.restore.assert_called_once_with(session)

    def test_upgrade_from_three_adapters_installs_missing_side_adapters(self):
        existing = {name: [name] for name in ("original", "left", "right")}
        upgraded = {**existing, **{name: [name] for name in ("four", "five", "six")}}
        self.preflight(existing)
        self.groups.side_effect = [existing, upgraded, upgraded]
        process = Mock()
        self.elevate.return_value = {"hProcess": process}
        with patch.object(workspace.win32event, "WaitForSingleObject"), \
             patch.object(workspace.win32process, "GetExitCodeProcess", return_value=0), \
             patch.object(workspace.time, "sleep"):
            workspace.first_run()
        self.assertEqual(self.elevate.call_args.kwargs["lpParameters"], "install")
        self.restore.assert_called_once_with(session)

    def test_provisioning_uses_owned_center_only_when_no_original_exists(self):
        for groups, action in (({}, "provision-center"), ({"original": ["v"]}, "install")):
            with self.subTest(action=action):
                self.preflight(groups)
                self.elevate.side_effect = OSError("injected setup failure")
                with self.assertRaises(OSError):
                    workspace.first_run()
                self.journal.assert_called_once()
                self.assertEqual(self.elevate.call_args.kwargs["lpParameters"], action)
                self.restore.assert_called_once_with(session)
