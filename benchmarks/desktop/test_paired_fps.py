from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import paired_fps


def trial_log(hashes, median=159, invalid=False):
    lines = [f"{name} SHA256 {digest}" for name, digest in hashes.items()]
    lines.append("Round 1: 5 moving side windows, side app foreground.")
    for n in range(1, 6):
        lines.append(f"Side {n} source presents/s: min 164, median 165, max 166; physical-output unique IDs/s: "
                     "min 59, median 60, max 61; 300 missing IDs, 0 unread samples; longest output gap 18 ms.")
    lines.extend([f"Physical-output unique IDs/s: min 155, median {median}, max 164; 130 missing IDs, "
                  "1 accumulated updates, 0 unread samples; longest output gap 20 ms.",
                  "Source Present call to desktop update: p50 41.85 ms, p95 48.33 ms (5392 matched frame IDs).",
                  "Strict refresh check: inconclusive.", "Center 150 FPS floor: met across 32 complete output intervals."])
    if invalid:
        lines.append("Paired comparison lacks complete readable markers: Side 2.")
    return "\n".join(lines)


class PairedRuns(unittest.TestCase):
    def test_duplicate_role_is_not_a_complete_measurement(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "six-verification.log").write_text(trial_log({}))
            trial = paired_fps.read_arm(root, {}, False)
            self.assertTrue(paired_fps.metrics(trial))
            trial["scores"].append(dict(trial["scores"][0]))
            self.assertEqual(paired_fps.metrics(trial), {})

    def test_alternates_builds_validates_artifacts_and_scores_paired_differences(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / "setup.json").write_text("{}")
            def build(label, name):
                folder = root / label
                folder.mkdir()
                exe = folder / (name + ".exe")
                exe.write_bytes(b"common-app-host")
                exe.with_suffix(".dll").write_bytes(label.encode())
                return exe
            a, b, producer = build("a", "Vrm"), build("b", "Vrm"), build("p", "DesktopMotion")
            seen = []
            def measure(mode, output, env):
                exe = Path(env["VRM_BENCH_PAIRED_PROJECTOR"])
                self.assertEqual((mode, env["VRM_BENCH_PAIRED_ROUND"], env["VRM_PROFILE_CENTER_SELECTION"]),
                                 ("six", "1", "1"))
                seen.append(exe)
                hashes = paired_fps.binary_hashes(producer) | paired_fps.binary_hashes(exe)
                median = 161 if exe == b else 159
                (output / "six-verification.log").write_text(trial_log(hashes, median), encoding="utf-8")
                (output / "six-projector.log").write_text("Center selection: example", encoding="utf-8")
                return 0
            with patch.object(paired_fps, "PRODUCER", producer), redirect_stdout(io.StringIO()) as report:
                self.assertEqual(paired_fps.run_pairs(root, a, b, 2, True, {}, measure, dict), 0)
            self.assertEqual(seen, [a, b, b, a])
            self.assertIn("Center median FPS: n=2, median +2.00, range [+2.00, +2.00], SD 0.00", report.getvalue())
            self.assertIn("Center longest output gap (ms): 20.00 -> 20.00", report.getvalue())
            self.assertIn("Worst side output gap (ms): 18.00 -> 18.00", report.getvalue())
            data = json.loads((root / "pairs.json").read_text())
            first = data["pairs"][0]["candidate"]
            self.assertEqual((first["latency_p50_ms"], first["latency_p95_ms"], first["strict"]), (41.85, 48.33, "inconclusive"))
            invalid_run = root / "invalid-run"
            invalid_run.mkdir()
            (invalid_run / "setup.json").write_text("{}")
            def unreadable_measure(mode, output, env):
                code = measure(mode, output, env)
                with (output / "six-verification.log").open("a") as log:
                    log.write("\nPaired comparison lacks complete readable markers: Side 2.\n")
                return code
            with patch.object(paired_fps, "PRODUCER", producer), redirect_stdout(io.StringIO()) as report:
                self.assertEqual(paired_fps.run_pairs(invalid_run, a, b, 1, True, {}, unreadable_measure, dict), 1)
            self.assertIn("Excluded from paired deltas", report.getvalue())

    def test_rejects_stale_binary_and_excludes_unreadable_side(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            hashes = {"Vrm.dll": "a" * 64}
            (root / "six-verification.log").write_text(trial_log(hashes, invalid=True))
            with self.assertRaisesRegex(RuntimeError, "hashes"):
                paired_fps.read_arm(root, {"Vrm.dll": "b" * 64}, False)
            trial = paired_fps.read_arm(root, hashes, False)
            self.assertEqual(paired_fps.metrics(trial), {})
            (root / "six-projector.log").write_text("Ctrl+Alt+F12 exits.")
            with self.assertRaisesRegex(RuntimeError, "instrumentation"):
                paired_fps.read_arm(root, hashes, True)
