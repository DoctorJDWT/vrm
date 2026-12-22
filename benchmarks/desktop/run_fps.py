"""Run the workstation FPS standard through the normal VRM session host."""
import argparse
import functools
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time

import psutil
import win32api
import win32con
import win32event
import win32gui
import win32process

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
WEBCAM = ROOT / "prototypes/webcam"
sys.path.insert(0, str(WEBCAM))
import monitor_settings as ms
import recovery


def describe_setup(fixture):
    settings = {}
    for name in ("background.png", "live-wallpaper.json", "performance-settings.json", "center-fps-goal.json",
                 "fps-follow-active.json", "hand-gestures.json", "camera-visibility.json", "workspace-theme.json"):
        path = ms.PATH.with_name(name)
        settings[name] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    gpu = shutil.which("nvidia-smi")
    return {"protocol": "g7-fps-v1", "windows": platform.version(), "python": platform.python_version(),
            "gpu_driver": subprocess.check_output(
                [gpu, "--query-gpu=name,driver_version", "--format=csv,noheader"], text=True).strip() if gpu else None,
            "layout_sha256": hashlib.sha256(fixture.read_bytes()).hexdigest(), "settings_sha256": settings}


def finish_session(host, stop, result_log, folder, mode):
    """Retain shutdown evidence and release our handle even if the host stalls."""
    try:
        if host.poll() is None:
            win32event.SetEvent(stop)
            host.wait(timeout=60)
    finally:
        stop.Close()
        if result_log is not None:
            projector_log = result_log.with_name(result_log.name.removesuffix("-verification.log") + "-projector.log")
            if projector_log.is_file():
                shutil.copyfile(projector_log, folder / f"{mode}-projector.log")


def measure(mode, folder, env):
    log = folder / f"{mode}-host.log"
    result_log = None
    flags = ["--window-mode"] if mode == "window" else ["--persistent-adapters", "--verify-refresh"]
    profile_dir = folder / f"{mode}-settings"
    profile_dir.mkdir()
    fixture = HERE / "window-fps-layout.json"
    settings = ms.load(fixture)
    for name in ("live-wallpaper.json", "performance-settings.json", "center-fps-goal.json",
                 "fps-follow-active.json", "hand-gestures.json", "camera-visibility.json", "workspace-theme.json"):
        source = ms.PATH.with_name(name)
        if source.exists():
            shutil.copyfile(source, profile_dir / name)
    if mode == "six":
        extra = ms.defaults(["Monitor 6"])["Monitor 6"]
        extra.update(x=18, y=32, scale=55, desktop_x=-960, desktop_y=2160)
        settings["Monitor 6"] = extra
        for role, pane in settings.items():
            pane.update(enabled=True, refresh_hz=165 if role == "Center" else 60)
        ms.save({"center_goal": 165, "follow_active": True}, destination=profile_dir / "performance-settings.json")
        ms.save({}, destination=profile_dir / "live-wallpaper.json")
        env = {**env, "VRM_BENCH_BORDERLESS_CENTER": "1", "VRM_BENCH_RENDER_ADAPTER": "RTX 5090",
               "VRM_BENCH_OBSERVER_WARMUP": "1", "VRM_BENCH_SIX_STANDARD": "1",
               "VRM_QUALIFICATION_CENTER_FLOOR": "150"}
    ms.save(settings, destination=profile_dir / "monitors.json")
    shutil.copyfile(fixture, profile_dir / "window-layout.json")
    # Hold the handle for this session's lifetime, including partial startup.
    stop = win32event.CreateEvent(None, True, False, recovery.STOP)
    if win32api.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        stop.Close()
        raise RuntimeError("A VRM session is already using the shutdown event.")
    with log.open("w", encoding="utf-8") as out:
        host = subprocess.Popen([sys.executable, "-Bu", str(Path(__file__).resolve()), "--session-host", str(profile_dir), *flags],
                                cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                if host.poll() is not None:
                    raise RuntimeError(f"Session exited during startup. See {log}")
                hwnd = win32gui.FindWindow(None, "VRM projector")
                if hwnd:
                    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
                    try:
                        process = psutil.Process(pid)
                    except psutil.NoSuchProcess:
                        continue
                    if any(parent.pid == host.pid for parent in process.parents()):
                        break
                time.sleep(.25)
            else:
                raise TimeoutError(f"Projector startup timed out. See {log}")

            if mode == "window":
                ready = win32event.OpenEvent(win32con.SYNCHRONIZE, False,
                                             process.environ()["VRM_WORKSPACE_READY_EVENT"])
                try:
                    if win32event.WaitForSingleObject(ready, 30000) != 0:
                        raise TimeoutError(f"Window projector was not ready. See {log}")
                finally:
                    ready.Close()
                return subprocess.call([sys.executable, "-Bu", str(HERE / "verify_zones.py"), "--standard",
                                        "--output-directory", str(folder / "window")],
                                       cwd=ROOT, env=env)
            soak_minutes = int(env.get("VRM_BENCH_SOAK_MINUTES", "0"))
            deadline = time.monotonic() + (soak_minutes * 60 + 360 if soak_minutes else 360)
            next_sample = 0
            while time.monotonic() < deadline and host.poll() is None:
                if soak_minutes and time.monotonic() >= next_sample:
                    next_sample = time.monotonic() + 10
                    for child in psutil.Process(host.pid).children(recursive=True):
                        try:
                            memory = child.memory_info()
                            row = {"time": time.time(), "pid": child.pid, "name": child.name(),
                                   "rss": memory.rss, "private": memory.private, "handles": child.num_handles(),
                                   "threads": child.num_threads(), "cpu": sum(child.cpu_times()[:2])}
                            with (folder / "resources.jsonl").open("a", encoding="utf-8") as samples:
                                samples.write(json.dumps(row) + "\n")
                        except (psutil.NoSuchProcess, psutil.AccessDenied):
                            pass
                match = re.search(r"Verification exit (\d+)\. Results: (.+)",
                                  log.read_text(encoding="utf-8", errors="replace"))
                if match:
                    result_log = Path(match[2].strip())
                    shutil.copyfile(result_log, folder / f"{mode}-verification.log")
                    print(result_log.read_text(encoding="utf-8"), flush=True)
                    return int(match[1])
                time.sleep(1)
            raise RuntimeError(f"Monitor verification did not finish. See {log}")
        finally:
            finish_session(host, stop, result_log, folder, mode)
            if host.returncode or recovery.PATH.exists() or len(win32api.EnumDisplayMonitors()) != 1:
                raise RuntimeError(f"Check desktop restoration before another run. See {log}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("six", "window", "monitor", "all"), default="six")
    parser.add_argument("--baseline", type=Path, help="Baseline Release Vrm.exe for paired six-monitor trials.")
    parser.add_argument("--candidate", type=Path, help="Candidate Release Vrm.exe for paired six-monitor trials.")
    parser.add_argument("--pairs", type=int, help="Number of baseline/candidate pairs (default 4).")
    parser.add_argument("--profile-center-selection", action="store_true", help="Log Center selection in the six-monitor workload.")
    parser.add_argument("--soak-minutes", type=int, choices=range(15, 31), metavar="15..30",
                        help="Six-display reliability run with six focus-alternating rounds and idle pauses.")
    args = parser.parse_args()
    paired = args.baseline is not None and args.candidate is not None
    if args.soak_minutes and (paired or args.mode != "six" or args.profile_center_selection):
        parser.error("Soak uses unprofiled, unpaired six-display mode.")
    if (args.baseline is None) != (args.candidate is None):
        parser.error("Specify both --baseline and --candidate.")
    if paired and args.mode != "six":
        parser.error("Paired comparisons use the six-monitor workload.")
    if args.pairs is not None and not paired:
        parser.error("--pairs requires two builds.")
    if args.profile_center_selection and args.mode != "six":
        parser.error("--profile-center-selection requires --mode six.")
    if args.pairs is not None and args.pairs < 1:
        parser.error("--pairs must be positive.")
    if win32gui.FindWindow(None, "VRM projector") or recovery.PATH.exists():
        parser.error("Close the active workspace and finish any pending desktop recovery first.")
    monitors = win32api.EnumDisplayMonitors()
    if len(monitors) != 1:
        parser.error("Start on the single physical G7.")
    device = win32api.GetMonitorInfo(monitors[0][0])["Device"]
    screen = win32api.EnumDisplaySettings(device, -1)
    if (screen.PelsWidth, screen.PelsHeight, screen.DisplayFrequency) != (3840, 2160, 165):
        parser.error("The reference output is 3840 × 2160 at 165 Hz.")
    fixture = HERE / "window-fps-layout.json"
    if not paired and (ROOT / "bin/Vrm.exe").exists():
        parser.error("This checkout resolves a packaged bin/Vrm.exe ahead of the Release build.")
    projects = [HERE / "DesktopMotion.csproj"] if paired else [ROOT / "Vrm.csproj", HERE / "DesktopMotion.csproj"]
    for project in projects:
        subprocess.run(["dotnet", "build", str(project), "-c", "Release"], cwd=ROOT, check=True)
    folder = ROOT / "bin/measurements" / time.strftime("fps-standard-%Y%m%d-%H%M%S")
    folder.mkdir(parents=True)
    def current_setup():
        return {**describe_setup(fixture), "protocol": "g7-soak-v1" if args.soak_minutes else "g7-fps-v1",
                "profile_center_selection": args.profile_center_selection,
                "soak_minutes": args.soak_minutes}
    (folder / "setup.json").write_text(json.dumps(current_setup(), indent=2) + "\n", encoding="utf-8")
    print(folder, flush=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(
        ("VRM_BENCH_", "VRM_QUALIFICATION_", "VRM_PROFILE_"))}
    env["VRM_BENCH_WINDOW_LAYOUT"] = str(fixture)
    if args.soak_minutes:
        env["VRM_BENCH_SOAK_MINUTES"] = str(args.soak_minutes)
    if args.profile_center_selection:
        env["VRM_PROFILE_CENTER_SELECTION"] = "1"
    if paired:
        from paired_fps import run_pairs
        return run_pairs(folder, args.baseline, args.candidate, args.pairs or 4, args.profile_center_selection,
                         env, measure, current_setup)
    modes = ("six", "window", "monitor") if args.mode == "all" else (args.mode,)
    status = max(measure(mode, folder, env) for mode in modes)
    if not args.soak_minutes:
        subprocess.run([sys.executable, str(HERE / "compare_fps.py"), str(folder)], check=True)
    return status


if __name__ == "__main__":
    if sys.argv[1:2] == ["--session-host"]:
        ms.PATH = Path(sys.argv[2]) / "monitors.json"
        del sys.argv[1:3]
        import desktop_session
        if projector := os.environ.get("VRM_BENCH_PAIRED_PROJECTOR"):
            desktop_session.run_preview = functools.partial(desktop_session.run_preview, projector_exe=Path(projector))
        desktop_session.launch()
    else:
        raise SystemExit(main())
