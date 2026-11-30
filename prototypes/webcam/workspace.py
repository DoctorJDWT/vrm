"""Installed desktop entry point. Start menu and recovery run as the current user."""
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback
import tkinter as tk

import pywintypes
import win32api
import win32con
import win32event
import win32process
from win32com.shell import shell, shellcon
from tkinter import messagebox

import desktop_session as session
import recovery

ROOT = Path(__file__).resolve().parents[2]


def show_launch_error(message):
    root = None
    try:
        from glass_panel import show_prompt

        root = tk.Tk()
        root.withdraw()
        root.iconbitmap(default=str(session.WORKSPACE_ICON))
        session.ms.theme(root)
        primary = win32api.MonitorFromPoint((0, 0), win32con.MONITOR_DEFAULTTOPRIMARY)
        area = win32api.GetMonitorInfo(primary)["Work"]
        show_prompt(root, "VRM Workspace", message, area)
    except Exception:
        traceback.print_exc()
        messagebox.showerror("VRM Workspace", message, parent=root)
    finally:
        if root is not None:
            root.destroy()


def first_run():
    current = session.displays()
    groups = session.virtual_groups()
    existing = session.persistent_groups(groups)
    base = set(groups) - set(existing)
    if len(base) > 1:
        raise RuntimeError("Multiple independent Virtual Display Driver installations are present.")
    expected_sides = len(session.PERSISTENT_SIDE_SLOTS)
    adapters_ready = len(existing) == expected_sides and len(base) == 1
    output = session.physical_output(current, groups, allow_active_virtual=len(existing) >= 2 and len(base) == 1)
    # Check the actual model and obtain a camera frame before any change to Windows.
    console = ROOT / "python/python.exe"
    try:
        result = subprocess.run([console, "-E", "-s", "-B", str(session.HERE / "preview.py"), "--probe", "1"],
                                stdout=sys.stdout, stderr=sys.stderr, timeout=20,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise RuntimeError("The webcam did not respond. Reconnect it and retry.") from None
    if result.returncode:
        raise RuntimeError("VRM could not read camera 0. Connect a webcam, enable desktop camera access, and close apps using it.")
    helper = ROOT / "bin/VrmPersistentAdapters.exe"

    def side_adapter_status():
        code = subprocess.run([helper, "verify-sides"], creationflags=subprocess.CREATE_NO_WINDOW).returncode
        if code == 3010:
            raise RuntimeError("Windows requires a restart. Restart the PC, then launch VRM again.")
        return code

    if adapters_ready and side_adapter_status() == 0:
        return
    recovery.write(output, groups, session.api.EnumDisplaySettings(output, -1), session.api.GetCursorPos())
    try:
        try:
            process = shell.ShellExecuteEx(fMask=shellcon.SEE_MASK_NOCLOSEPROCESS, lpVerb="runas",
                lpFile=str(helper), lpDirectory=str(helper.parent),
                lpParameters="install" if base else "provision-center", nShow=0)["hProcess"]
        except pywintypes.error as error:
            if error.winerror == 1223:
                raise RuntimeError("Windows canceled adapter setup. Launch VRM to try again.") from None
            raise
        try:
            win32event.WaitForSingleObject(process, win32event.INFINITE)
            code = win32process.GetExitCodeProcess(process)
        finally:
            process.Close()
        if code == 3010:
            raise RuntimeError("Windows requires a restart. Restart the PC, then launch VRM again.")
        if code:
            raise RuntimeError(f"Windows adapter setup returned {code}. Inspect Device Manager before retrying.")
        deadline = time.monotonic() + 60
        stable = None
        while time.monotonic() < deadline:
            groups = session.virtual_groups()
            if len(groups) == expected_sides + 1 and len(session.persistent_groups(groups)) == expected_sides:
                if stable == groups:
                    break
                stable = groups
                time.sleep(3)
            else:
                stable = None
                time.sleep(.25)
        else:
            raise RuntimeError("The six virtual adapters did not finish enumerating.")
        code = side_adapter_status()
        if code:
            raise RuntimeError(f"Virtual adapter health verification returned {code}. Inspect Device Manager before retrying.")
    finally:
        recovery.restore(session)


def main():
    if sys.argv[1:2] == ["--qualify"] and len(sys.argv) in (4, 5):
        kit = Path(sys.argv[2]).resolve()
        if not (kit / "verify.py").is_file() or not 1 <= int(sys.argv[3]) <= 360:
            raise ValueError("Expected the extracted qualification kit and a target refresh rate.")
        os.environ["VRM_QUALIFICATION_KIT"] = str(kit)
        os.environ["VRM_QUALIFICATION_HZ"] = sys.argv[3]
        if len(sys.argv) == 5:
            if not 1 <= int(sys.argv[4]) <= int(sys.argv[3]):
                raise ValueError("The Center FPS floor must be between 1 and the target refresh rate.")
            os.environ["VRM_QUALIFICATION_CENTER_FLOOR"] = sys.argv[4]
        sys.argv[1:] = ["--persistent-adapters", "--verify-refresh"]
        session.launch(first_run)
        return
    if sys.argv[1:] not in ([], ["--window-mode"], ["--hybrid-mode"], ["--restore"], ["--recover-pending"]):
        raise ValueError("Unsupported VRM launcher option.")
    if not sys.argv[1:] or sys.argv[1] in ("--window-mode", "--hybrid-mode"):
        sys.argv.append("--persistent-adapters")
    session.launch(first_run)


if __name__ == "__main__":
    qualifying = sys.argv[1:2] == ["--qualify"]
    directory = Path(os.environ["LOCALAPPDATA"]) / "VRM"
    directory.mkdir(parents=True, exist_ok=True)
    # Keep output from the GUI host and console children available for support.
    log = directory / "workspace.log"
    with log.open("a", encoding="utf-8", buffering=1) as stream:
        sys.stdout = sys.stderr = stream
        try:
            print(time.strftime("%Y-%m-%d %H:%M:%S"), "Workspace host PID", os.getpid(), sys.argv[1:])
            main()
        except Exception as error:
            traceback.print_exc()
            if qualifying:
                # Measure.cmd consumes this status after desktop restoration.
                # Console qualification must also finish on an unattended failure.
                sys.exit(error.returncode if isinstance(error, subprocess.CalledProcessError) else 1)
            show_launch_error(f"{error}\n\nLog: {log}")
            sys.exit(1)
