"""Measure source, projector and output frame IDs with moving native windows."""
import argparse
import ctypes
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import tempfile
import time

import win32api
import pywintypes
import win32con
import win32gui
import win32process


EXE = Path(__file__).parent / "bin/Release/net10.0-windows10.0.26100.0/DesktopMotion.exe"
if (Path(__file__).parent / "motion/DesktopMotion.exe").is_file():
    EXE = Path(__file__).parent / "motion/DesktopMotion.exe"
TITLE = "VRM desktop motion benchmark"
PROJECTED = re.compile(r"Motion verification: ([\d.]+) unique IDs/s, (\d+) skipped IDs, longest gap ([\d.]+) ms, (\d+) readback misses")
OBSERVED = re.compile(r"observation: ([\d.]+) unique IDs/s, (\d+) skipped IDs, (\d+) valid samples, (\d+) accumulated updates, (\d+) readback misses, (\d+) invalid samples, longest gap ([\d.]+) ms")


def show_benchmark(process, display):
    deadline = time.monotonic() + 5
    last_point = None
    last_focus = None
    last_display = None
    while time.monotonic() < deadline:
        owned = []
        def collect(hwnd, _):
            if (win32gui.GetWindowText(hwnd) == TITLE and
                    win32process.GetWindowThreadProcessId(hwnd)[1] == process.pid):
                owned.append(hwnd)
            return True
        win32gui.EnumWindows(collect, None)
        if owned:
            hwnd = owned[0]
            # Windows can leave even a topmost benchmark behind the foreground app.
            if win32gui.GetForegroundWindow() != hwnd:
                win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
                win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
                try:
                    win32gui.SetForegroundWindow(hwnd)
                except pywintypes.error as error:
                    last_focus = str(error)
            win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0,
                win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE)
            time.sleep(.15)
            point = win32gui.ClientToScreen(hwnd, (16, 16))
            last_point = point
            monitor = win32api.MonitorFromPoint(point, win32con.MONITOR_DEFAULTTONULL)
            last_display = win32api.GetMonitorInfo(monitor)["Device"] if monitor else None
            misplaced = False
            if os.environ.get("VRM_BENCH_SIX_STANDARD") == "1":
                # Marker coordinates assume the exact requested client origin,
                # not merely membership of the requested monitor.
                for target, _, _ in win32api.EnumDisplayMonitors():
                    info = win32api.GetMonitorInfo(target)
                    if info["Device"] == display:
                        x, y, right, bottom = info["Monitor"]
                        fullscreen = win32gui.GetClientRect(hwnd)[2:] == (right - x, bottom - y)
                        offset = 0 if fullscreen else 100
                        expected = (x + offset, y + offset)
                        misplaced = win32gui.ClientToScreen(hwnd, (0, 0)) != expected
                        if misplaced:
                            win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, *expected,
                                                  0, 0, win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE)
                        break
            if misplaced:
                continue
            if (last_display == display and
                    win32gui.GetAncestor(win32gui.WindowFromPoint(point), win32con.GA_ROOT) == hwnd):
                if win32gui.GetForegroundWindow() == hwnd:
                    return
                # The shell can reject programmatic activation. Only click the
                # verified producer when the cursor actually reached its client.
                win32api.SetCursorPos(point)
                if (win32api.GetCursorPos() == point and
                        win32gui.WindowFromPoint(point) == hwnd):
                    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0)
                    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0)
        time.sleep(.1)
    raise RuntimeError(f"Benchmark frame marker on {display} is not visible at {last_point} "
                       f"(point on {last_display}, foreground HWND {win32gui.GetForegroundWindow()}, "
                       f"last activation error {last_focus}).")


def rate_summary(values):
    return f"min {min(values):.1f}, median {statistics.median(values):.1f}, max {max(values):.1f}"


def covered_seconds(lines):
    # Older builds emitted one row per nominal second. Slow presents can make
    # a complete interval last considerably longer, so prefer the measured time.
    return sum(float(m[1]) if (m := re.search(r"window ([\d.]+) s\b", line)) else 1 for line in lines)


def check_projector(monitor):
    if monitor is not None and not monitor.is_running():
        raise RuntimeError("Projector exited during verification.")


def tracked_marker_points(output, channel):
    import sys
    sys.path.insert(0, os.environ.get("VRM_BENCH_MODULES", str(Path(__file__).resolve().parents[2] / "prototypes/webcam")))
    import numpy as np
    import preview
    from layout_preview import LayoutPreview

    bridge = LayoutPreview(channel)
    try:
        eye = preview.NEUTRAL if os.environ.get("VRM_BENCH_SIX_STANDARD") == "1" else np.array(bridge.eye())
    finally:
        bridge.close()
    width = float(os.environ["VRM_BENCH_SCREEN_WIDTH"])
    layout = json.loads(os.environ["VRM_START_LAYOUT"])
    geometry = preview.workspace_world(layout, width, eye)
    mode = win32api.EnumDisplaySettings(output, -1)
    scale = np.array([mode.PelsWidth / preview.VIEW_WIDTH, mode.PelsHeight / preview.VIEW_HEIGHT])
    points = []
    for role in layout:
        pivot = preview.surface_midpoint(geometry[role])
        point = preview.project(pivot, width)[0] * scale
        points.extend(str(round(axis)) for axis in point)
    return points


def collect(process, timeout, monitor, path):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        check_projector(monitor)
        try:
            process.wait(timeout=.5)
            return path.read_text(errors="replace")
        except subprocess.TimeoutExpired:
            continue
    raise RuntimeError("Measurement process did not finish.")


def report_paired_latency(folder):
    def read(name):
        with (folder / name).open() as stream:
            frequency = int(stream.readline())
            samples = dict(tuple(map(int, line.split(","))) for line in stream)
        return frequency, samples
    hz, source = read("source.csv")
    output_hz, output = read("output.csv")
    common = source.keys() & output.keys()
    if not common or hz != output_hz:
        raise RuntimeError("No comparable desktop update timestamps.")
    delays = sorted(1000 * (output[key] - source[key]) / hz for key in common)
    print(f"Virtual desktop update to physical desktop update: p50 {statistics.median(delays):.2f} ms, "
          f"p95 {delays[math.ceil(.95 * len(delays))-1]:.2f} ms "
          f"({len(common)} matched, {len(source)} virtual and {len(output)} physical frame IDs).", flush=True)


def score_center_floor(rows, complete_coverage, floor):
    """Count only observed IDs. A coalesced update cannot increase that count."""
    if not complete_coverage or not rows or any(not row[2] or row[5] for row in rows):
        return "inconclusive"
    below = [row for row in rows if row[0] < floor]
    if not below:
        return "met"
    if any(not row[3] and not row[4] for row in below):
        return "below"
    return "inconclusive"


def measure(log, seconds, center, output, sides, focus_side, monitor, compare_desktops=False, pane_points=None,
            source_only=False, target_hz=165, center_floor_fps=None):
    processes = {}
    folder = Path(tempfile.mkdtemp(prefix="vrm-measure-"))
    pointer = win32api.GetCursorPos()
    old_focus = win32gui.GetForegroundWindow()
    side_labels = [f"Side {i+1}" for i in range(len(sides))]
    coverage_errors = []
    marker_errors = []
    observer_warmup = 5 if os.environ.get("VRM_BENCH_OBSERVER_WARMUP") == "1" else 0
    profile_center = os.environ.get("VRM_PROFILE_CENTER_SELECTION") == "1"

    def start(display, duration, *options, trace=None, profile_producer=False):
        path = folder / f"child-{len(processes)}.log"
        env = {**os.environ, "VRM_FRAME_TIMING_TRACE": str(trace)} if trace is not None else None
        if profile_producer:
            env = {**(env if env is not None else os.environ), "VRM_PROFILE_CENTER_PRODUCER": "1"}
        with path.open("wb") as stream:
            process = subprocess.Popen([str(EXE), display.split("DISPLAY")[-1], str(duration), *options],
                stdout=stream, stderr=subprocess.STDOUT, env=env)
        processes[process] = path
        return process

    def read(process, timeout):
        output_text = collect(process, timeout, monitor, processes[process])
        if process.returncode:
            raise RuntimeError(f"Measurement process {process.pid} exited with code {process.returncode}. "
                               f"{output_text[-800:].strip()}")
        return output_text

    def source_rates(producer, role, timeout):
        # After the output observer exits, every source interval we need has
        # already been flushed. Leave the extra producer lifetime for slow starts.
        if not source_only and producer.poll() is None:
            source_text = processes[producer].read_text(errors="replace")
        else:
            source_text = read(producer, timeout)
        lines = source_text.splitlines()
        if lines:
            print(role, lines[0], flush=True)
        samples = [line for line in lines if " source presents/s" in line]
        if samples and " s ending " in samples[0]:
            aligned = []
            for line in samples:
                match = re.search(r"window ([\d.]+) s ending (\d+)", line)
                if match and window_start <= int(match[2]) / 1000 - float(match[1]) and int(match[2]) / 1000 <= window_end:
                    aligned.append(line)
            samples = aligned
        else:
            samples = samples[5:5+seconds]
        rates = [float(n) for n in re.findall(r" ([\d.]+) source presents/s", "\n".join(samples))]
        if not rates or covered_seconds(samples) < seconds - 4:
            raise RuntimeError(f"{role} source measurements unavailable.")
        if role == "Center" and (profile_center or center_floor_fps is not None):
            print("Center producer intervals:", *samples, sep="\n", flush=True)
            for line in lines:
                if line.startswith("Center producer stall QPC:"):
                    print(line, flush=True)
        if role == "Center" and profile_center:
            for line in lines:
                if re.fullmatch(r"Center source QPC: \d+(,\d+)*", line):
                    print(line, flush=True)
        return rates

    def observations(text, label):
        lines = [line for line in text.splitlines() if line.startswith(label + " observation:")]
        rows = [[float(n) for n in row] for row in OBSERVED.findall("\n".join(lines))][1:-1]
        if not rows:
            raise RuntimeError(f"{label} observer returned no complete intervals.")
        complete = len(rows) == len(lines) - 2 and covered_seconds(lines[1:-1]) >= seconds - 4
        if not complete or any(not r[2] or r[4] or r[5] for r in rows):
            marker_errors.append(label)
            print(f"Measurement lacks complete readable markers: {label}.", flush=True)
        if not complete or any(not r[2] or r[3] or r[4] or r[5] for r in rows):
            coverage_errors.append(f"{label} observer has incomplete coverage: {len(rows)} intervals, "
                               f"{sum(r[3] for r in rows):g} accumulated, {sum(r[4] for r in rows):g} unread, "
                               f"{sum(r[5] for r in rows):g} invalid samples.")
        return rows, complete

    try:
        producer_options = ["--pane-marker"] if pane_points else []
        side_producers = []
        for side in sides:
            side_process = start(side, seconds + 15 + 6 * len(sides), *producer_options)
            show_benchmark(side_process, side)
            side_producers.append(side_process)
        center_options = ["--borderless"] if os.environ.get("VRM_BENCH_BORDERLESS_CENTER") == "1" else []
        if center_options:
            print("Center workload: borderless fullscreen.", flush=True)
        source = start(center, seconds + 15, *producer_options, *center_options, profile_producer=profile_center)
        show_benchmark(source, center)
        if focus_side and side_producers:
            show_benchmark(side_producers[0], sides[0])
        area = next(win32api.GetMonitorInfo(h)["Monitor"] for h, _, _ in win32api.EnumDisplayMonitors()
                    if win32api.GetMonitorInfo(h)["Device"] == center)
        win32api.SetCursorPos((area[0] + 500, area[1] + 400))
        time.sleep(5)
        window_start = time.time()
        window_end = window_start + seconds
        if source_only:
            passed = True
            for role, producer, display in zip(["Center", *side_labels], [source, *side_producers], [center, *sides]):
                rates = source_rates(producer, role, seconds + 30)
                print(f"{role} source presents/s without output observer: {rate_summary(rates)}", flush=True)
                target = win32api.EnumDisplaySettings(display, -1).DisplayFrequency
                passed &= min(rates) >= target - 1.1 and (role != "Center" or target >= target_hz)
            return passed
        with log.open(encoding="utf-8", errors="replace") as reader:
            if pane_points and (channel := os.environ.get("VRM_BENCH_POSE_CHANNEL")):
                pane_points = tracked_marker_points(output, channel)
            source_id = center.split("DISPLAY")[-1]
            reader.seek(0, 2)
            if compare_desktops:
                local_point = [str((area[2]-area[0])//2-12), str((area[3]-area[1])//2-12)]
                upstream = start(center, seconds, "--observe-output", source_id,
                                 *(local_point if pane_points else []), trace=folder / "source.csv")
            points = list(pane_points[:2]) if pane_points else []
            if pane_points:
                for i, side in enumerate(sides, 1):
                    points.extend([side.split("DISPLAY")[-1], *pane_points[2*i:2*i+2]])
            window_start = time.time() + observer_warmup
            observer = start(output, seconds, "--observe-output", source_id, *points,
                             trace=folder / "output.csv" if compare_desktops else None)
            observed = read(observer, seconds + 20)
            window_end = window_start + seconds
            if profile_center:
                print(f"Nominal observer window: UTC start_ms={round(window_start*1000)} "
                      f"end_ms={round(window_end*1000)} (excludes warm-up).", flush=True)
                windows = [line for line in observed.splitlines() if line.startswith("Center desktop window: ")]
                print(*windows[1:-1], sep="\n", flush=True)
            projected = reader.read()
            if compare_desktops:
                observations(read(upstream, 15), "Output")
                report_paired_latency(folder)
        sides_pass = True
        for role, display, producer in zip(side_labels, sides, side_producers if pane_points else []):
            rows, _ = observations(observed, role)
            rates = [r[0] for r in rows]
            lost = sum(int(r[1]) for r in rows)
            missed = sum(int(r[4]) for r in rows)
            producer_rates = source_rates(producer, role, seconds + 30)
            print(f"{role} source presents/s: {rate_summary(producer_rates)}; physical-output unique IDs/s: "
                  f"{rate_summary(rates)}; {lost} missing IDs, {missed} unread samples; longest output gap {max(r[6] for r in rows):.2f} ms.", flush=True)
            target = win32api.EnumDisplaySettings(display, -1).DisplayFrequency
            sides_pass &= (min(producer_rates) >= target - 1.1 and min(rates) >= target - 1.1
                           and not (lost or missed))
        src = source_rates(source, "Center", 20)
        # Exclude partial reporting windows at experiment boundaries.
        projected_lines = [line for line in projected.splitlines() if PROJECTED.search(line)][1 + observer_warmup:-1]
        inner = [[float(n) for n in row] for row in PROJECTED.findall("\n".join(projected_lines))]
        outer, complete_output = observations(observed, "Output")
        if center_floor_fps is not None:
            output_intervals = [line for line in observed.splitlines() if line.startswith("Output observation:")]
            print("Scored Center output intervals:", *output_intervals[1:-1], sep="\n", flush=True)
            for line in observed.splitlines():
                if " desktop gap QPC: " in line or line.startswith("Output gap frames:"):
                    print(line, flush=True)
        skipped = sum(int(row[1]) for row in inner)
        observer_skips = sum(int(row[1]) for row in outer)
        projector_misses = sum(int(row[3]) for row in inner)
        observer_misses = sum(int(row[4]) for row in outer)
        accumulated = sum(int(row[3]) for row in outer)
        print(f"Source presents/s: {rate_summary(src)}", flush=True)
        if inner:
            print(f"Projector unique IDs/s: {rate_summary([r[0] for r in inner])}; {skipped} skipped IDs; "
                  f"{projector_misses} unread samples; longest submit gap {max(r[2] for r in inner):.2f} ms.", flush=True)
        print(f"Physical-output unique IDs/s: {rate_summary([r[0] for r in outer])}; "
              f"{observer_skips} missing IDs, {accumulated} accumulated updates, {observer_misses} unread samples; "
              f"longest output gap {max(r[6] for r in outer):.2f} ms.", flush=True)
        for line in observed.splitlines():
            if line.startswith("Source Present call to desktop update:"):
                print(line, flush=True)
        if not inner or covered_seconds(projected_lines) < seconds - 4:
            coverage_errors.append(f"Insufficient reporting intervals: source {len(src)}, "
                                   f"projector {len(inner)}, physical output {len(outer)}.")
        actual = min(win32api.EnumDisplaySettings(device, -1).DisplayFrequency for device in (center, output))
        strict_passed = (sides_pass and actual >= target_hz and min(src) >= actual - 1.1
                         and all(row[0] >= actual - 1.1 for row in inner + outer)
                         and not (skipped or observer_skips or accumulated or observer_misses))
        if center_floor_fps is not None:
            strict = ("inconclusive" if coverage_errors or projector_misses
                      else "met" if strict_passed else "below or with misses")
            floor = score_center_floor(outer, complete_output, center_floor_fps)
            print(f"Strict refresh check: {strict}.", flush=True)
            print(f"Center {center_floor_fps} FPS floor: {floor} across {len(outer)} complete output intervals.", flush=True)
            if floor == "inconclusive":
                raise RuntimeError("Incomplete Center observations for the requested FPS floor.")
            return floor == "met" and not marker_errors
        if coverage_errors:
            raise RuntimeError(" ".join(coverage_errors))
        if projector_misses:
            raise RuntimeError(f"Projector instrumentation missed {projector_misses} samples.")
        return strict_passed
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
            process.wait()
        try:
            evidence = log.parent / (log.stem + "-children")
            evidence.mkdir(exist_ok=True)
            destination = Path(tempfile.mkdtemp(prefix="round-", dir=evidence))
            for child_log in folder.iterdir():
                if child_log.is_file():
                    shutil.copy2(child_log, destination / child_log.name)
            print(f"Raw measurement logs: {destination}", flush=True)
        except OSError as exc:
            print(f"Could not preserve raw logs; retained at {folder}: {exc}", flush=True)
        else:
            try:
                shutil.rmtree(folder)
            except OSError as exc:
                print(f"Could not remove temporary benchmark logs at {folder}: {exc}", flush=True)
        try:
            win32api.SetCursorPos(pointer)
        except OSError as exc:
            print(f"Could not restore the saved pointer position: {exc}", flush=True)
        if old_focus and win32gui.IsWindow(old_focus):
            try:
                win32gui.SetForegroundWindow(old_focus)
            except (OSError, pywintypes.error) as exc:
                print(f"Could not restore foreground HWND {old_focus}: {exc}", flush=True)


def main():
    six_standard = os.environ.get("VRM_BENCH_SIX_STANDARD") == "1"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("center")
    parser.add_argument("output")
    parser.add_argument("--sides", nargs="+", default=[])
    parser.add_argument("--pane-points", nargs="+", help="Output pixel coordinates for the center marker followed by each side marker.")
    parser.add_argument("--seconds", type=int, default=35 if six_standard else 60)
    parser.add_argument("--projector-pid", type=int)
    parser.add_argument("--target-hz", type=int, default=165)
    parser.add_argument("--center-floor-fps", type=int,
        help="Score each measured output interval against this Center FPS floor. Report the strict refresh result separately.")
    paired = six_standard and os.environ.get("VRM_BENCH_PAIRED_ROUND") == "1"
    parser.add_argument("--rounds", type=int, default=1 if paired else 3)
    parser.add_argument("--focus", choices=("cycle", "center", "side"), default="side" if six_standard else "cycle")
    parser.add_argument("--source-only", action="store_true", help="Measure producers with the physical output observer disabled.")
    parser.add_argument("--compare-desktops", action="store_true",
        help="Also observe the virtual desktop and compare update times for the same frame IDs.")
    args = parser.parse_args()
    soak_minutes = int(os.environ.get("VRM_BENCH_SOAK_MINUTES", "0"))
    if soak_minutes:
        if not six_standard or paired or not 15 <= soak_minutes <= 30:
            parser.error("Soak requires unpaired six-display mode and 15..30 minutes.")
        args.seconds, args.rounds = soak_minutes * 10, 6
    if args.source_only and args.compare_desktops:
        parser.error("--source-only cannot compare desktop output timestamps.")
    if args.center_floor_fps is not None and (args.source_only or args.center_floor_fps < 1):
        parser.error("--center-floor-fps requires a positive target and the output observer.")
    if args.focus == "side" and not args.sides:
        parser.error("--focus side requires at least one side display.")
    if args.pane_points and len(args.pane_points) != 2 * (1 + len(args.sides)):
        parser.error("Provide one pair of marker coordinates for each measured pane.")
    if args.seconds < 10 or args.rounds < 1:
        parser.error("Use at least 10 seconds and one round.")
    ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    monitor = None
    if args.projector_pid:
        import psutil
        monitor = psutil.Process(args.projector_pid)
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            check_projector(monitor)
            if "Tracked desktop:" in args.log.read_text(encoding="utf-8", errors="replace"):
                break
            time.sleep(.3)
        else:
            raise RuntimeError("Projector did not start reporting frame timings.")
    binaries = [EXE, EXE.with_suffix(".dll")]
    if monitor:
        projector = Path(monitor.exe())
        binaries.extend([projector, projector.with_suffix(".dll")])
    for path in binaries:
        if path.is_file():
            print(f"{path.name} SHA256 {hashlib.sha256(path.read_bytes()).hexdigest()}", flush=True)
    modes = [("Center", args.center), *((f"Side {i+1}", d) for i, d in enumerate(args.sides)), ("Output", args.output)]
    if six_standard:
        import sys
        sys.path.insert(0, os.environ["VRM_BENCH_MODULES"])
        import desktop_session
        from layout_preview import LayoutPreview
        groups = desktop_session.virtual_groups()
        owners = {display: group for group, displays in groups.items() for display in displays}
        devices = [args.center, *args.sides]
        expected = [(3840, 2160, args.target_hz), (1080, 1920, 60), (1080, 1080, 60), (1920, 1080, 60),
                    (1080, 1080, 60), (1920, 1080, 60), (3840, 2160, args.target_hz)]
        actual = [(m.PelsWidth, m.PelsHeight, m.DisplayFrequency)
                  for m in (win32api.EnumDisplaySettings(d, -1) for _, d in modes)]
        if actual != expected or len({owners.get(d) for d in devices if d in owners}) != 6:
            raise RuntimeError("Six-monitor standard requires six distinct source adapters and the configured modes. "
                               f"Expected {expected}, observed {actual}.")
        layout = json.loads(os.environ["VRM_START_LAYOUT"])
        bridge = LayoutPreview(os.environ["VRM_BENCH_POSE_CHANNEL"])
        try:
            bridge.write({"panes": layout, "eye": [0, 0, .83],
                          "sources": {r: desktop_session.ms.aspects(p)[0] for r, p in layout.items()}})
        finally:
            bridge.close()
    for role, device in modes:
        print(f"{role} {device}: {win32api.EnumDisplaySettings(device, -1).DisplayFrequency} Hz", flush=True)
    failed = inconclusive = 0
    if not args.source_only and os.environ.get("VRM_BENCH_OBSERVER_WARMUP") == "1":
        print("The output observer runs for five seconds before scoring steady-state frame delivery.", flush=True)
    for index in range(args.rounds):
        sides = args.sides if args.focus != "cycle" or args.pane_points or index % 3 else []
        focus_side = bool(sides and (args.focus == "side" or (args.focus == "cycle" and index % 3 == 2)))
        if soak_minutes:
            focus_side = bool(index % 2)
            if index:
                print("Idle pause: 10 seconds with benchmark producers closed.", flush=True)
                for _ in range(10):
                    check_projector(monitor)
                    time.sleep(1)
        print(f"Round {index+1}: {len(sides)} moving side windows, "
              f"{'side' if focus_side else 'center'} app foreground.", flush=True)
        try:
            if not measure(args.log, args.seconds, args.center, args.output, sides, focus_side, monitor,
                           args.compare_desktops, args.pane_points, args.source_only, args.target_hz, args.center_floor_fps):
                failed += 1
        except RuntimeError as error:
            check_projector(monitor)
            print(f"Inconclusive round: {error}", flush=True)
            inconclusive += 1
    print(f"Rounds: {args.rounds - failed - inconclusive} passed, {failed} below target or with misses, "
          f"{inconclusive} inconclusive.", flush=True)
    return int(bool(failed or inconclusive))


if __name__ == "__main__":
    raise SystemExit(main())
