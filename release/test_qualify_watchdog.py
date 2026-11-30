from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import qualify_watchdog as qualification


class InstalledWatchdogEvidence(unittest.TestCase):
    def test_preflight_reports_unavailable_primary(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            recovery = Mock(PATH=root / "journal.json")
            with patch.object(qualification, "installed_runtime", return_value=(root, Mock(), recovery)), \
                    patch.object(qualification, "runonce", return_value=None), \
                    patch.object(qualification, "desktop", side_effect=RuntimeError("no primary")), \
                    patch.object(subprocess, "Popen") as start:
                with self.assertRaisesRegex(qualification.UnsupportedDisplay, "no primary"):
                    qualification.qualify({"steps": {}})
                start.assert_not_called()

    def test_unchanged_desktop_is_partial_and_wrong_restoration_fails(self):
        for changed, restored in ((False, True), (True, True), (True, False)):
            with self.subTest(changed=changed, restored=restored), ExitStack() as mocks:
                root = Path(mocks.enter_context(tempfile.TemporaryDirectory()))
                recovery = Mock(PATH=root / "journal.json")
                mocks.enter_context(patch.object(qualification, "installed_runtime", return_value=(root, Mock(), recovery)))
                baseline = {"monitor_id": "source", "PelsWidth": 1920}
                alternate = {**baseline, "PelsWidth": 1600}
                registered = subprocess.list2cmdline([str(root / "python/pythonw.exe"), "-EsB",
                                                      str(root / "prototypes/webcam/workspace.py"), "--recover-pending"])
                mocks.enter_context(patch.object(qualification, "runonce", side_effect=[None, registered, None, None, None]))
                mocks.enter_context(patch.object(qualification, "desktop", side_effect=[
                    baseline, baseline if restored else alternate, baseline, baseline]))
                child = Mock(pid=123)
                child.poll.return_value = 1
                child.wait.return_value = 1
                child.kill.side_effect = lambda: recovery.PATH.unlink()

                def start(command, **kwargs):
                    recovery.PATH.write_text(json.dumps({"id": "snapshot", "monitor": "source"}))
                    Path(command[-1]).write_text(json.dumps({
                        "host_pid": child.pid, "baseline": baseline, "during": alternate if changed else baseline,
                        "journal_id": "snapshot"}))
                    return child

                mocks.enter_context(patch.object(subprocess, "Popen", side_effect=start))
                restore = mocks.enter_context(patch.object(subprocess, "run"))
                report = {"steps": {}}
                if not restored:
                    with self.assertRaisesRegex(RuntimeError, "did not restore"):
                        qualification.qualify(report)
                    restore.assert_not_called()
                elif not changed:
                    with self.assertRaises(qualification.UnsupportedDisplay):
                        qualification.qualify(report)
                    self.assertEqual(report["steps"]["repeat_restore"], "passed")
                    self.assertNotIn("changed_resolution_restored", report["steps"])
                else:
                    qualification.qualify(report)
                    self.assertEqual(restore.call_count, 2)
                    self.assertEqual(report["steps"]["changed_resolution_restored"], "passed")
