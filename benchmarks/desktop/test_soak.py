"""Keep reliability workloads out of paired performance comparisons."""
import subprocess
import sys
import unittest
import tempfile
from unittest.mock import Mock, patch
import run_fps
from pathlib import Path

class SoakArguments(unittest.TestCase):
    def test_shutdown_timeout_preserves_log_and_closes_event(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            log = folder / "source-verification.log"
            (folder / "source-projector.log").write_text("shutdown evidence")
            host, stop = Mock(), Mock()
            host.poll.return_value = None
            host.wait.side_effect = subprocess.TimeoutExpired("host", 60)
            with patch.object(run_fps.win32event, "SetEvent") as signal:
                with self.assertRaises(subprocess.TimeoutExpired):
                    run_fps.finish_session(host, stop, log, folder, "six")
            signal.assert_called_once_with(stop)
            stop.Close.assert_called_once_with()
            self.assertEqual((folder / "six-projector.log").read_text(), "shutdown evidence")

    def test_incompatible_or_unbounded_runs_fail_before_display_access(self):
        runner = Path(__file__).with_name("run_fps.py")
        for flags in (["--soak-minutes", "14"], ["--soak-minutes", "31"],
                      ["--soak-minutes", "15", "--mode", "window"],
                      ["--soak-minutes", "15", "--profile-center-selection"],
                      ["--soak-minutes", "15", "--baseline", "missing/Vrm.exe", "--candidate", "missing/Vrm.exe"]):
            with self.subTest(flags=flags):
                result = subprocess.run([sys.executable, str(runner), *flags], capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 2)
                self.assertTrue("invalid choice" in result.stderr or "Soak uses unprofiled" in result.stderr, result.stderr)

if __name__ == "__main__":
    unittest.main()
