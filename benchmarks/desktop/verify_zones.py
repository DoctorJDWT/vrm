"""Measure distinct tagged frames in the Window mode backbuffer immediately before Present."""
import argparse
import ctypes
import hashlib
import json
import mmap
import os
import struct
import statistics
from pathlib import Path
import subprocess
import sys
import time

import win32api
import pywintypes
import win32con
import win32gui
import win32process
import psutil

import verify

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "prototypes/webcam"))
import monitor_settings as ms
import window_zones
from layout_preview import LayoutPreview


def observe(pid, roles, points, tags, folder, seconds, round_number):
    duration = ctypes.c_longlong()
    ctypes.windll.kernel32.QueryPerformanceFrequency(ctypes.byref(duration))
    frequency = duration.value
    capacity, header, stride = 32768, 128, 48
    with mmap.mmap(-1, header + capacity*stride, tagname=rf"Local\VRMZoneProbe-{pid}") as memory:
        memory[:header] = bytes(header)
        struct.pack_into("<i", memory, 4, len(points))
        for i, point in enumerate(points):
            struct.pack_into("<ii", memory, 16 + 8*i, *point)
        struct.pack_into("<i", memory, 0, 1)
        try:
            deadline = time.monotonic() + 5
            while not struct.unpack_from("<i", memory, 8)[0]:
                if time.monotonic() >= deadline:
                    raise RuntimeError("Projector did not publish backbuffer samples. Rebuild the Window mode projector.")
                time.sleep(.05)
            time.sleep(seconds+1)
            count, misses = struct.unpack_from("<ii", memory, 8)
            if count == capacity:
                raise RuntimeError("The measurement exceeded the sample buffer.")
            # The probe publishes fixed-stride records. Snapshot only the published prefix.
            record = struct.Struct("<q" + "I" * len(points) + f"{stride - 8 - 4 * len(points)}x")
            rows = list(record.iter_unpack(memory[header:header + count * stride]))
        finally:
            struct.pack_into("<i", memory, 0, 0)
    path = folder / f"{round_number}-pre-present.csv"
    with path.open("w") as out:
        print("qpc," + ",".join(roles), file=out)
        for row in rows:
            print(",".join(map(str, row)), file=out)
    if not rows or rows[-1][0] - rows[0][0] < seconds*frequency:
        raise RuntimeError("Incomplete pre-Present interval coverage.")
    print(f"{count} pre-Present samples, {misses} GPU readback misses, QPC frequency {frequency}.", flush=True)
    start = rows[0][0]
    stop = start + seconds * frequency
    for i, (role, tag) in enumerate(zip(roles, tags)):
        column = i + 1
        marker_red = 128 + tag % 96
        rates = [0]*seconds
        previous = changed = None
        invalid = skipped = 0
        gap = 0
        for row in rows:
            tick = row[0]
            if tick >= stop:
                break
            color = row[column]
            if (color >> 16) & 255 != marker_red:
                invalid += 1
                continue
            frame = color & 65535
            if previous == frame:
                continue
            if previous is not None:
                skipped += (frame - previous - 1) & 65535
                gap = max(gap, tick-changed)
            rates[(tick - start) // frequency] += 1
            previous, changed = frame, tick
        if invalid:
            print(f"{role}: inconclusive, {invalid} samples lacked the producer marker.", flush=True)
        else:
            print(f"{role}: min {min(rates)}, median {statistics.median(rates):g}, max {max(rates)} distinct IDs/s; "
                  f"{skipped} skipped, longest gap {1000*gap/frequency:.2f} ms.", flush=True)
        yield {"role": role, "min_fps": min(rates), "median_fps": statistics.median(rates),
               "max_fps": max(rates), "skipped_ids": skipped, "invalid_samples": invalid,
               "readback_misses": misses, "longest_gap_ms": 1000 * gap / frequency}


def run(seconds, rounds, screen_width, target_hz, restore_apps=False, standard=False, output_directory=None):
    ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    monitors = win32api.EnumDisplayMonitors()
    projector = win32gui.FindWindow(None, "VRM projector")
    if len(monitors) != 1 or not projector:
        raise RuntimeError("Start Window mode on the single physical test output first.")
    pid = win32process.GetWindowThreadProcessId(projector)[1]
    environment = psutil.Process(pid).environ()
    host = int(environment.get("VRM_ZONE_HOST", 0))
    if not host:
        raise RuntimeError("Select Window mode before running this test.")
    info = win32api.GetMonitorInfo(monitors[0][0])
    display = info["Device"].split("DISPLAY")[-1]
    bounds = info["Monitor"]
    workspace = window_zones.WindowWorkspace(screen_width)
    layout_override = environment.get("VRM_BENCH_WINDOW_LAYOUT")
    settings = ms.load(Path(layout_override)) if layout_override else workspace.settings()
    zones = workspace.rects(settings, bounds)
    main = win32gui.SendMessage(projector, 0x8069, 0, 0)
    if standard:
        profile = Path(__file__).with_name("window-fps-layout.json")
        if (settings != ms.load(profile) or list(zones) != ["Center", "Left", "Right", "Monitor 4", "Monitor 5"]
                or main != 0 or bounds != (0, 0, 3840, 2160)
                or (seconds, rounds, screen_width, target_hz) != (60, 3, .70, 165)):
            raise RuntimeError("The standard requires the reference layout, Center main, 4K165, and default timing.")
    def assigned(index):
        return win32gui.SendMessage(projector, 0x8064, index, 0)
    if not restore_apps and any(assigned(i) for i in range(len(zones))):
        raise RuntimeError("Run the frame-delivery test with empty zones to preserve your assigned apps.")
    target = win32api.EnumDisplaySettings(info["Device"], -1).DisplayFrequency
    if target != target_hz:
        raise RuntimeError(f"Windows reports {target} Hz on the output. This test requests {target_hz} Hz.")
    folder = output_directory or ROOT / "bin/measurements" / time.strftime("window-zones-%Y%m%d-%H%M%S")
    folder.mkdir(parents=True)
    print(f"{folder}\n{info['Device']} at {target} Hz. {len(zones)} moving windows.", flush=True)
    producer_hash = hashlib.sha256(verify.EXE.with_suffix(".dll").read_bytes()).hexdigest()
    print("DesktopMotion.dll SHA256", producer_hash)
    report = {"protocol": "window-fps-v1" if standard else "custom", "display": info["Device"],
              "bounds": bounds, "refresh_hz": target, "seconds_per_round": seconds, "zones": zones,
              "producer_sha256": producer_hash,
              "projector_sha256": hashlib.sha256(Path(psutil.Process(pid).exe()).with_suffix(".dll").read_bytes()).hexdigest(),
              "rounds": []}
    passed = True
    for n in range(rounds):
        children = []
        points, windows, tags = [], [], []
        displaced = {}
        focus = win32gui.GetForegroundWindow()
        bridge = LayoutPreview(environment["VRM_SETTINGS_EVENT"].removesuffix("-settings"))
        version = None
        try:
            if bridge.read()[1]:
                raise RuntimeError("Close the layout editor before testing.")
            # Hold the sampled points still and keep the zones visible while measuring.
            eye = (0, 0, .83) if standard else bridge.eye()
            bridge.write({"eye": eye, "panes": {r: settings[r] for r in zones},
                          "sources": {r: ms.aspects(settings[r])[0] for r in zones}})
            version = bridge.version
            win32gui.PostMessage(host, 0x8066, os.getpid(), 0)
            for i, (role, (l,t,r,b)) in enumerate(zones.items()):
                pane = settings.get(role) or ms.defaults((role,))[role]
                w,h = pane["width"], pane["height"]
                if pane["orientation"] % 2:
                    w,h = h,w
                bw = min(max(1000, w//2), w-100)
                bh = min(max(600, h//2), h-100)
                if i == main:
                    # Place the main marker at the center of the physical desktop.
                    width, height = r-l, b-t
                    l, t = (bounds[0]+bounds[2]-width)//2, (bounds[1]+bounds[3]-height)//2
                    r, b = l+width, t+height
                tag = 40+i
                tags.append(tag)
                log = folder / f"{n+1}-{role}.log"
                with log.open("w") as stream:
                    p = subprocess.Popen([verify.EXE, display, str(seconds+35), "--zone",
                        *map(str,(tag,l-bounds[0],t-bounds[1],r-l,b-t,bw,bh))], stdout=stream, stderr=subprocess.STDOUT)
                children.append(p)
                deadline = time.monotonic() + 5
                owned = []
                def collect(hwnd, _):
                    if (win32gui.GetWindowText(hwnd) == verify.TITLE and
                            win32process.GetWindowThreadProcessId(hwnd)[1] == p.pid):
                        owned.append(hwnd)
                    return True
                while not owned and time.monotonic() < deadline and p.poll() is None:
                    win32gui.EnumWindows(collect, None)
                    time.sleep(.05)
                if not owned or win32gui.GetWindowRect(owned[0]) != (l,t,r,b):
                    raise RuntimeError(f"{role} window did not occupy the requested rectangle. {log}")
                windows.append(owned[0])
                if i == main:
                    continue
                if prior := assigned(i):
                    if not restore_apps:
                        raise RuntimeError(f"{role} was assigned during setup.")
                    displaced[i] = (prior, win32process.GetWindowThreadProcessId(prior)[1])
                win32gui.PostMessage(host, 0x8063, i, owned[0])
                deadline = time.monotonic() + 5
                while win32gui.SendMessage(projector, 0x8064, i, 0) != owned[0]:
                    if time.monotonic() >= deadline:
                        raise RuntimeError(f"{role} did not bind to its app window.")
                    time.sleep(.05)
                if not n:
                    print(f"{role} zone {(l,t,r,b)}, render buffer {bw}x{bh}.")
            focus_index = 1 if n % 3 == 2 and len(windows) > 1 else 0
            win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
            win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
            try:
                win32gui.SetForegroundWindow(windows[focus_index])
            except pywintypes.error:
                pass  # Keep the observed foreground in the report when Windows declines focus.
            # Keep the desktop producer visible beneath the capture-excluded projector
            # when another app receives focus. Only change the test window's placement.
            flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE
            win32gui.SetWindowPos(windows[main], win32con.HWND_TOPMOST, 0, 0, 0, 0, flags)
            win32gui.SetWindowPos(windows[main], projector, 0, 0, 0, 0, flags)
            time.sleep(4)
            focused = win32gui.GetForegroundWindow()
            focus_ok = focused == windows[focus_index]
            foreground = list(zones)[windows.index(focused)] if focused in windows else "outside workload"
            for i in range(len(zones)):
                packed = win32gui.SendMessage(projector, 0x8065, i, 0)
                if packed == -1:
                    raise RuntimeError("Show the zones for verification and pause camera auto-hide.")
                x, y = packed & 0xffff, (packed >> 16) & 0xffff
                cover = win32gui.GetAncestor(win32gui.WindowFromPoint((bounds[0]+x,bounds[1]+y)), win32con.GA_ROOT)
                if cover != projector:
                    raise RuntimeError(f"Zone {i+1} sample covered by {win32gui.GetClassName(cover)} "
                                       f"(producer {cover in windows}).")
                points.append([x,y])
            print(f"Round {n+1}, foreground {foreground}, requested {list(zones)[focus_index]}.", flush=True)
            scores = list(observe(pid, list(zones), points, tags, folder, seconds, n+1))
            if any(p.poll() is not None for p in children):
                raise RuntimeError("A producer exited early.")
            qualified = focus_ok and all(not (s["invalid_samples"] or s["readback_misses"]) for s in scores)
            on_target = qualified and all(s["min_fps"] >= target-1 and not s["skipped_ids"] for s in scores)
            passed &= on_target
            report["rounds"].append({"number": n+1, "requested_focus": list(zones)[focus_index],
                                     "foreground": foreground, "eye": eye, "points": points,
                                     "result": "pass" if on_target else "below target" if qualified else "inconclusive",
                                     "scores": scores})
            (folder / "summary.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        finally:
            if win32gui.IsWindow(host):
                win32gui.PostMessage(host, 0x8066, 0, 0)
            if version is not None and bridge.version == version:
                bridge.write(None)
            bridge.close()
            for p in children:
                if p.poll() is None:
                    p.terminate()
                p.wait()
            for index, (hwnd, original_pid) in displaced.items():
                if (win32gui.IsWindow(projector) and win32gui.IsWindow(host) and
                    assigned(index) in (0, windows[index]) and win32gui.IsWindow(hwnd) and
                    win32process.GetWindowThreadProcessId(hwnd)[1] == original_pid and
                    all(assigned(i) != hwnd for i in range(len(zones)))):
                    win32gui.PostMessage(host, 0x8063, index, hwnd)
            if focus and win32gui.IsWindow(focus):
                try:
                    win32gui.SetForegroundWindow(focus)
                except pywintypes.error:
                    pass
    return 0 if passed else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--screen-width", type=float, default=.70)
    parser.add_argument("--target-hz", type=int, default=165)
    parser.add_argument("--standard", action="store_true", help="Run the fixed five-zone 4K165 comparison protocol.")
    parser.add_argument("--output-directory", type=Path, help="Create this new directory for raw samples and scores.")
    parser.add_argument("--restore-apps", action="store_true",
                        help="Temporarily replace occupied app zones and restore surviving assignments after each round.")
    options = parser.parse_args()
    if options.seconds < 10 or options.rounds < 1 or options.screen_width <= 0:
        parser.error("Measure at least one ten-second round with a positive screen width.")
    raise SystemExit(run(options.seconds, options.rounds, options.screen_width, options.target_hz,
                         options.restore_apps, options.standard, options.output_directory))
