"""Force host loss using the installed recovery runtime on a disposable GitHub Windows runner."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import winreg

import pywintypes
import win32api
import win32con


class UnsupportedDisplay(RuntimeError):
    pass


def installed_runtime():
    root = Path(sys.executable).resolve().parents[1]
    if not (root / "components.json").is_file():
        raise RuntimeError("Use python.exe from the installed VRM Workspace package.")
    sys.path.insert(0, str(root / "prototypes/webcam"))
    import desktop_session
    import recovery
    return root, desktop_session, recovery


def runonce():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\RunOnce") as key:
            return winreg.QueryValueEx(key, "VRMRecoverDesktop")[0]
    except FileNotFoundError:
        return None


def desktop(session, recovery):
    active = session.displays()
    if len(active) != 1:
        raise RuntimeError(f"Expected one active display, found {len(active)}.")
    name, info = next(iter(active.items()))
    if not info["Flags"] & 1:
        raise RuntimeError("The active output is not marked primary.")
    try:
        device = recovery.monitor_id(name)
        mode = win32api.EnumDisplaySettings(name, -1)
    except pywintypes.error as error:
        raise RuntimeError("No identifiable primary output and current display mode.") from error
    if not device:
        raise RuntimeError("Windows returned an empty monitor interface ID.")
    return {"output": name, "monitor_id": device, "primary": True,
            **{k: getattr(mode, k) for k in ("Position_x", "Position_y", "PelsWidth", "PelsHeight",
                                             "DisplayOrientation", "DisplayFrequency")}}


def alternate_mode(name, original):
    resolutions = set()
    index = 0
    while True:
        try:
            option = win32api.EnumDisplaySettings(name, index)
        except pywintypes.error:
            break
        index += 1
        if (option.DisplayOrientation == original.DisplayOrientation and option.BitsPerPel == original.BitsPerPel
                and option.DisplayFrequency == original.DisplayFrequency):
            resolutions.add((option.PelsWidth, option.PelsHeight))
    resolutions.discard((original.PelsWidth, original.PelsHeight))
    for width, height in sorted(resolutions, key=lambda size:
                                abs(size[0] - original.PelsWidth) + abs(size[1] - original.PelsHeight)):
        mode = win32api.EnumDisplaySettings(name, -1)
        mode.PelsWidth, mode.PelsHeight = width, height
        mode.Fields = win32con.DM_PELSWIDTH | win32con.DM_PELSHEIGHT
        if win32api.ChangeDisplaySettingsEx(name, mode, win32con.CDS_TEST) == 0:
            return mode
    return None


def host(ready):
    _, session, recovery = installed_runtime()
    # Exercise the production mutex, journal, login hook, and watchdog process
    # without requiring a camera or a GPU compositor in the hosted runner.
    with recovery.session_guard(session, []) as stop:
        if stop is None:
            raise RuntimeError("Disposable host did not acquire the session mutex.")
        before = desktop(session, recovery)
        output = before["output"]
        mode = win32api.EnumDisplaySettings(output, -1)
        alternate = alternate_mode(output, mode)
        recovery.write(output, session.virtual_groups(), mode, win32api.GetCursorPos())
        if alternate is not None:
            session.stage(output, alternate)
            session.commit()
        during = desktop(session, recovery)
        if alternate is not None and (during["PelsWidth"], during["PelsHeight"]) != (alternate.PelsWidth, alternate.PelsHeight):
            raise RuntimeError("Windows accepted the staged resolution but did not apply it.")
        checkpoint = {"host_pid": os.getpid(), "baseline": before, "during": during,
                      "journal_id": json.loads(recovery.PATH.read_text(encoding="utf-8"))["id"]}
        temporary = ready.with_suffix(".tmp")
        temporary.write_text(json.dumps(checkpoint), encoding="utf-8")
        temporary.replace(ready)
        # Parent calls TerminateProcess. A timeout must never count as a forced-exit pass.
        time.sleep(75)
        raise TimeoutError("Qualification did not terminate the disposable host.")


def wait_until(predicate, child=None):
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        if predicate():
            return
        if child is not None and child.poll() is not None:
            raise RuntimeError(f"Disposable host exited before its checkpoint (code {child.returncode}).")
        time.sleep(.1)
    raise TimeoutError("Timed out waiting for installed recovery.")


def qualify(report):
    root, session, recovery = installed_runtime()
    entry = root / "prototypes/webcam/workspace.py"
    if recovery.PATH.exists() or runonce() is not None:
        raise RuntimeError("The runner already has a pending VRM desktop recovery.")
    try:
        baseline = desktop(session, recovery)
    except (RuntimeError, pywintypes.error) as error:
        # An unidentifiable hosted display is a capability limit at preflight.
        # Losing it after the journal is armed is a failed restoration.
        raise UnsupportedDisplay(str(error)) from error
    expected_login = subprocess.list2cmdline([str(root / "python/pythonw.exe"), "-EsB", str(entry), "--recover-pending"])
    restore = [sys.executable, "-EsB", str(entry), "--restore"]
    with tempfile.TemporaryDirectory() as folder:
        ready = Path(folder) / "ready.json"
        with (Path(folder) / "host.log").open("w+", encoding="utf-8") as log:
            child = subprocess.Popen([sys.executable, "-IsB", __file__, "--host", str(ready)],
                                     stdout=log, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                wait_until(ready.is_file, child)
                state = json.loads(ready.read_text(encoding="utf-8"))
                report.update(state)
                journal = json.loads(recovery.PATH.read_text(encoding="utf-8"))
                if (state["host_pid"] != child.pid or state["baseline"] != baseline or
                        state["journal_id"] != journal["id"] or journal["monitor"] != baseline["monitor_id"] or
                        runonce() != expected_login):
                    raise RuntimeError("Installed journal, RunOnce command, or host identity did not match.")
                report["steps"]["journal_and_runonce"] = "passed"
                child.kill()
                report["forced_host_exit_code"] = child.wait(timeout=10)
                if report["forced_host_exit_code"] == 0:
                    raise RuntimeError("Host exited normally before forced termination.")
                wait_until(lambda: not recovery.PATH.exists())
                report["after"] = desktop(session, recovery)
                if runonce() is not None or report["after"] != baseline:
                    raise RuntimeError("Watchdog cleanup did not restore the original primary and mode.")
                report["steps"]["watchdog_cleared_journal_and_runonce"] = "passed"
                for _ in range(2):
                    subprocess.run(restore, check=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
                    if recovery.PATH.exists() or runonce() is not None or desktop(session, recovery) != baseline:
                        raise RuntimeError("Repeated installed restore changed the recovered desktop.")
                report["steps"]["repeat_restore"] = "passed"
                if state["during"] == baseline:
                    raise UnsupportedDisplay("Watchdog ran, but Windows exposed no alternate resolution to restore.")
                report["steps"]["changed_resolution_restored"] = "passed"
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=10)
                log.seek(0)
                report["host_output"] = log.read()
                if recovery.PATH.exists():
                    subprocess.run(restore, check=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--installer-sha256")
    args = parser.parse_args()
    if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted" or os.environ.get("GITHUB_ACTIONS") != "true":
        parser.error("Run the forced-exit test only on the disposable GitHub-hosted Windows runner.")
    if args.host:
        host(args.host)
        return 0
    if not args.report or not args.installer_sha256:
        parser.error("--report and --installer-sha256 identify the exact CI installer")
    report = {"installer_sha256": args.installer_sha256, "steps": {}}
    try:
        qualify(report)
        report["status"] = "passed"
        return 0
    except UnsupportedDisplay as error:
        report.update(status="partial" if report["steps"] else "untested", reason=str(error))
        return 77
    except Exception as error:
        report.update(status="failed", error=str(error))
        raise
    finally:
        args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    raise SystemExit(main())
