"""Align profile-only Center measurements to the scored desktop windows."""

import argparse
from bisect import bisect_right
from collections import Counter
from pathlib import Path
import re


def trace_rows(log, prefix):
    return [line.removeprefix(prefix).split(",") for line in log.splitlines() if line.startswith(prefix)]


def interval_summary(ticks, start, end, hz):
    first, last = bisect_right(ticks, start), bisect_right(ticks, end)
    gaps = (ticks[i] - ticks[i-1] for i in range(first + 1, last))
    return f"{last-first} events, longest internal gap {1000*max(gaps, default=0)/hz:.2f} ms"


def report_waits(waits, start, end, hz):
    """Clip waits to the scored interval, including waits crossing its boundaries."""
    for kind in ("capture", "slot"):
        spans = [(max(start, a), min(end, b), wake, pending)
                 for label, a, b, wake, pending in waits
                 if label == kind and a < end and b > start]
        longest = max((b - a for a, b, _, _ in spans), default=0)
        total = sum(b - a for a, b, _, _ in spans)
        print(f"  Render {kind} waits: {len(spans)}, total {1000*total/hz:.2f} ms, "
              f"longest overlap {1000*longest/hz:.2f} ms; "
              f"timeouts {sum(wake == 258 for _, _, wake, _ in spans)}, "
              f"Center pending at wake {sum(bool(pending) for _, _, _, pending in spans)}.")


def dxgi_present_times(projector):
    """Match exact present IDs to DXGI sync references from their display refresh."""
    submissions, sync = {}, {}
    generation = 0
    for row in trace_rows(projector, "DXGI present: "):
        submit, last, displayed, refresh, sync_refresh, qpc, _, status = map(int, row)
        if status:
            generation += 1
            continue
        submissions[submit] = (generation, last)
        if displayed and refresh == sync_refresh and qpc:
            sync.setdefault((generation, displayed), (refresh, qpc))
    return {submit: (key[0], *sync[key]) for submit, key in submissions.items() if key in sync}


def report_marker_gaps(round_log, markers, hz, present_times=None):
    pattern = (r"Output desktop gap QPC: (\d+),(\d+); frequency \d+\.\s+"
               r"Output gap frames: IDs (\d+),(\d+); source submit QPC (\d+),(\d+);")
    for match in re.finditer(pattern, round_log):
        out1, out2, id1, id2, src1, src2 = map(int, match.groups())
        endpoints = []
        for marker, source, output in ((id1, src1, out1), (id2, src2, out2)):
            # IDs restart each round. Accept exactly one submission in this frame's lifetime.
            hits = [q for q in markers.get(marker, []) if 0 < source <= q <= output]
            if len(hits) == 1:
                endpoints.append(hits[0])
        if len(endpoints) != 2:
            print(f"  Desktop gap IDs {id1} and {id2}: projector endpoints unavailable or ambiguous.")
            continue
        ms = 1000 / hz
        projected = (endpoints[1] - endpoints[0]) * ms
        source = (src2 - src1) * ms
        output = (out2 - out1) * ms
        print(f"  Desktop gap IDs {id1} and {id2}: source submissions {source:.2f} ms apart, "
              f"projector submissions {projected:.2f} ms apart, desktop updates {output:.2f} ms apart. "
              f"Change in source-to-projector latency {projected-source:+.2f} ms, "
              f"projector-to-desktop latency {output-projected:+.2f} ms.")
        if present_times is not None:
            first, last = (present_times.get(t) for t in endpoints)
            if first and last and first[0] == last[0] and first[1] < last[1] and first[2] < last[2]:
                print(f"  DXGI displayed the matched presents {last[1]-first[1]} refreshes apart "
                      f"({(last[2]-first[2])*ms:.2f} ms between matching sync references).")
                displayed_ms = (last[2] - first[2]) * ms
                print(f"  Desktop-observer interval minus matched DXGI interval: {output-displayed_ms:+.2f} ms. "
                      "Desktop duplication timing alone cannot attribute this difference to renderer pacing.")
            else:
                print("  No continuous DXGI statistics with exact present and refresh matches for both frames.")


def report(folder, floor):
    projector = (folder / "six-projector.log").read_text(encoding="utf-8")
    verification = (folder / "six-verification.log").read_text(encoding="utf-8")
    frequency = re.search(r"Center frame trace: qpc_hz=(\d+)", projector)
    frames = trace_rows(projector, "Center frame: ")
    submissions = [int(row[0]) for row in trace_rows(projector, "Center submit: ")]
    if not frequency or not frames or not submissions:
        raise ValueError("Missing projector timing trace.")
    if "Center frame trace reached its capacity." in projector:
        raise ValueError("The projector timing trace reached capacity.")
    hz = int(frequency[1])
    waits = [(row[0], *map(int, row[1:])) for row in trace_rows(projector, "Render wait: ")]
    present_times = dxgi_present_times(projector)
    markers = {}
    for marker, tick in trace_rows(projector, "Center marker submit: "):
        markers.setdefault(int(marker), []).append(int(tick))
    frame_ticks = [int(row[0]) for row in frames]
    rounds = re.split(r"(?m)^Round \d+:", verification)[1:]
    if not rounds:
        raise ValueError("No benchmark rounds found in the verification log.")

    clean = low = 0
    all_decisions = Counter()
    low_decisions = Counter()
    for number, round_log in enumerate(rounds, 1):
        if markers:
            report_marker_gaps(round_log, markers, hz, present_times or None)
        source = [int(tick) for row in trace_rows(round_log, "Center source QPC: ") for tick in row]
        windows = trace_rows(round_log, "Center desktop window: ")
        if not source or not windows:
            raise ValueError(f"Round {number} is missing source or desktop timing.")
        worst = min(windows, key=lambda row: int(row[2]) / (int(row[1]) - int(row[0])))
        for index, window in enumerate(windows, 1):
            start, end, observed, _, coalesced, unread, invalid = map(int, window)
            if not (source[0] <= start < end <= source[-1] and frame_ticks[0] <= start < end <= frame_ticks[-1]):
                raise ValueError(f"Round {number} window {index} exceeds recorded trace coverage.")
            if window is worst:
                print(f"Round {number} lowest output interval {index}: {observed*hz/(end-start):.2f} FPS, "
                      f"{coalesced} accumulated, {unread} unread, {invalid} invalid.")
                for label, ticks in (("producer Present", source), ("capture selection", frame_ticks),
                                     ("Center submission", submissions)):
                    print(f"  {label}: {interval_summary(ticks, start, end, hz)}")
                report_waits(waits, start, end, hz)
            if coalesced or unread or invalid:
                continue
            clean += 1
            duration = (end - start) / hz
            selected = frames[bisect_right(frame_ticks, start):bisect_right(frame_ticks, end)]
            decisions = Counter(row[4] for row in selected if row[4] != "single")
            decisions["displaced"] = sum(int(row[3]) for row in selected)
            all_decisions.update(decisions)
            if observed * hz >= floor * (end - start):
                continue
            low += 1
            count_source = bisect_right(source, end) - bisect_right(source, start)
            count_submitted = bisect_right(submissions, end) - bisect_right(submissions, start)
            dequeued = sum(int(row[2]) for row in selected)
            low_decisions.update(decisions)
            print(f"Round {number}, window {index}: source {count_source/duration:.1f}, "
                  f"dequeued {dequeued/duration:.1f}, selected {len(selected)/duration:.1f}, "
                  f"submitted {count_submitted/duration:.1f}, desktop {observed/duration:.4f} FPS. "
                  f"{dict(decisions)}")
            for reason in ("ahead", "stale"):
                ages = [int(row[5]) / 10_000 for row in selected if row[4] == reason]
                if ages:
                    print(f"  {reason} older-frame age: {min(ages):.2f} to {max(ages):.2f} ms")
    print(f"{low} of {clean} clean windows below {floor:g} FPS. Selection decisions in those windows: {dict(low_decisions)}")
    print(f"Selection decisions across all clean windows: {dict(all_decisions)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--floor", type=float, default=150)
    args = parser.parse_args()
    report(args.folder, args.floor)
