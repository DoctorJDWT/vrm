"""Durable recovery for a workspace entered from one active physical display."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid
import winreg

import pywintypes
import win32api
import win32con
import win32event

MUTEX = r"Local\VRMWorkspaceSession"
STOP = MUTEX + "-stop"
PATH = Path(os.environ["LOCALAPPDATA"]) / "VRM" / "desktop-recovery.json"
MODE_FIELDS = ("Position_x", "Position_y", "PelsWidth", "PelsHeight", "DisplayOrientation",
               "DisplayFrequency", "DisplayFlags", "DisplayFixedOutput", "BitsPerPel", "Fields")


def monitor_id(name):
    return win32api.EnumDisplayDevices(name, 0, 1).DeviceID.casefold()


def login_recovery(enabled):
    entry = Path(__file__).with_name("workspace.py")
    python = entry.parents[2] / "python/pythonw.exe"
    if not python.is_file():
        return
    keyname = r"Software\Microsoft\Windows\CurrentVersion\RunOnce"
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, keyname, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            command = subprocess.list2cmdline([str(python), "-EsB", str(entry), "--recover-pending"])
            winreg.SetValueEx(key, "VRMRecoverDesktop", 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(key, "VRMRecoverDesktop")
            except FileNotFoundError:
                pass


def write(output, groups, physical, pointer):
    record = {"id": uuid.uuid4().hex, "monitor": monitor_id(output), "groups": list(groups),
              "mode": {key: getattr(physical, key) for key in MODE_FIELDS}, "pointer": list(pointer)}
    PATH.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=PATH.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(record, f)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, PATH)
    finally:
        tmp.unlink(missing_ok=True)
    login_recovery(True)
    # The child needs no webcam or compositor. The mutex prevents competing restores.
    subprocess.Popen([sys.executable, "-E", "-s", "-B", str(Path(__file__).with_name("desktop_session.py")),
                      "--watch", str(os.getpid()), record["id"]], creationflags=subprocess.CREATE_NO_WINDOW)


def restore(session, windows=()):
    if not PATH.exists():
        return
    record = json.loads(PATH.read_text(encoding="utf-8"))
    devices = session.adapters()
    groups = session.virtual_groups(devices)
    virtual = {name for names in groups.values() for name in names}
    output = None
    for device in devices:
        if device.DeviceName in virtual:
            continue
        try:
            if monitor_id(device.DeviceName) == record["monitor"]:
                output = device.DeviceName
                break
        except pywintypes.error:
            continue
    if output is None:
        raise RuntimeError("Reconnect the physical monitor used to start VRM, then choose Restore physical desktop.")
    owned = set(record["groups"]) | set(session.persistent_groups(groups))
    # Setup may have registered the dedicated center adapter after the snapshot.
    owned.update(session.persistent_groups(groups, slots=(session.PERSISTENT_CENTER_SLOT,)))
    sources = {name for key in owned for name in groups.get(key, ())}
    if set(session.displays()) - sources - {output}:
        raise RuntimeError("An additional display is active. Disconnect it and retry desktop recovery.")
    mode = win32api.EnumDisplaySettings(output, 0)
    for key in MODE_FIELDS:
        setattr(mode, key, record["mode"][key])
    original = {name: win32api.EnumDisplaySettings(name, 0) for name in sources}
    mode.Fields |= win32con.DM_POSITION
    session.restore_session(output, mode, original, windows, tuple(record["pointer"]))
    finish(session, output, mode)


def finish(session, output, expected):
    active = session.displays()
    if set(active) != {output} or not active[output]["Flags"] & 1:
        raise RuntimeError("Windows has not restored the physical primary display. Retry Restore physical desktop.")
    actual = win32api.EnumDisplaySettings(output, -1)
    for key in ("Position_x", "Position_y", "PelsWidth", "PelsHeight", "DisplayOrientation", "DisplayFrequency"):
        if getattr(actual, key) != getattr(expected, key):
            raise RuntimeError(f"Windows did not restore {key} on the physical monitor. Recovery was saved for retry.")
    login_recovery(False)
    PATH.unlink(missing_ok=True)


def wait_for_host(pid):
    try:
        handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False, pid)
    except pywintypes.error as error:
        if error.winerror == 87:  # Process already exited.
            return
        raise
    try:
        win32event.WaitForSingleObject(handle, win32event.INFINITE)
    finally:
        handle.Close()
