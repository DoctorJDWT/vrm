import tempfile
from contextlib import redirect_stdout
import io
import unittest
from pathlib import Path

from compare_fps import ROLES, compare, monitor_rounds


class MonitorReportTests(unittest.TestCase):
    def test_summary_requires_matching_qualified_rounds(self):
        scores = [dict(role=role, median_fps=160, min_fps=150, skipped_ids=0) for role in ROLES]
        reference = [dict(number=1, foreground="Left", scores=scores, result="measured", floor="met", strict="met")]
        for current in ([], [{**reference[0], "foreground": "Center"}],
                        [{**reference[0], "result": "inconclusive"}],
                        [{**reference[0], "incomplete_markers": ["Side 2"]}]):
            with self.subTest(current=current), redirect_stdout(io.StringIO()) as output:
                compare("six", current, reference)
            self.assertNotIn("Six-monitor summary:", output.getvalue())

    def test_missing_markers_are_retained_even_when_center_floor_passes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "verification.log"
            path.write_text("Round 1: 5 moving side windows, side app foreground.\n"
                            "Measurement lacks complete readable markers: Side 2.\n"
                            "Center 150 FPS floor: met across 32 complete output intervals.\n")
            row = monitor_rounds(path)[0]
        self.assertEqual(row["floor"], "met")
        self.assertTrue(row["incomplete_markers"])

    def test_delivery_uses_output_column_and_preserves_separate_floor_verdict(self):
        log = """Round 1: 5 moving side windows, side app foreground.
Side 5 source presents/s: min 160.0, median 165.0, max 166.0; physical-output unique IDs/s: min 58.0, median 59.9, max 60.7; 3364 missing IDs, 0 unread samples; longest output gap 27.64 ms.
Physical-output unique IDs/s: min 144.0, median 159.0, max 163.2; 202 missing IDs, 3 accumulated updates, 0 unread samples; longest output gap 17.45 ms.
Strict refresh check: inconclusive.
Center 150 FPS floor: below across 32 complete output intervals.
Round 2: 5 moving side windows, side app foreground.
Inconclusive round: source measurements unavailable.
"""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "verification.log"
            path.write_text(log, encoding="utf-8")
            first, second = monitor_rounds(path)
        self.assertEqual([(s["role"], s["median_fps"]) for s in first["scores"]],
                         [("Monitor 6", 59.9), ("Center", 159.0)])
        self.assertEqual((first["foreground"], first["strict"], first["floor"]), ("Left", "inconclusive", "below"))
        self.assertEqual(second["result"], "inconclusive")
