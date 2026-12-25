"""Durable recovery for workspace display changes."""
from contextlib import contextmanager, ExitStack
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import time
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

# GDI reports which fields it populated, but applying a mode requires explicitly
# selecting every saved dimension we subsequently verify.
RESTORE_FIELDS = (win32con.DM_POSITION | win32con.DM_PELSWIDTH | win32con.DM_PELSHEIGHT
                  | win32con.DM_DISPLAYORIENTATION | win32con.DM_DISPLAYFREQUENCY)


class DisplayTransitionError(RuntimeError):
    """The saved desktop could not be applied to the current display enumeration."""


RESTORE_TIMEOUT = 15


def retry_display_transition(operation, *args, **kwargs):
    deadline = time.monotonic() + RESTORE_TIMEOUT
    while True:
        try:
            return operation(*args, **kwargs)
        except (DisplayTransitionError, pywintypes.error) as error:
            if isinstance(error, pywintypes.error) and error.winerror not in (6, 31, 1167):
                raise
            if time.monotonic() >= deadline:
                raise
            time.sleep(.75)


DRIVER_SETTINGS = Path("C:/VirtualDisplayDriver/vdd_settings.xml")
MONITOR_COUNT = re.compile(rb"<monitors>\s*<count>\s*(\d+)\s*</count>")


def restore_driver_count(path, journal):
    if not journal.exists():
        return
    original = journal.read_bytes()
    if not original.isdigit() or len(original) > 10:
        raise ValueError("Invalid saved virtual display count.")
    replacement = b"1".ljust(len(original))
    if path.exists():
        with path.open("r+b", buffering=0) as stream:
            field = MONITOR_COUNT.search(stream.read())
            if field:
                stream.seek(field.start(1))
                if stream.read(len(replacement)) == replacement and field[1] == b"1":
                    stream.seek(field.start(1))
                    stream.write(original)
    journal.unlink()


@contextmanager
def single_head_driver(path=DRIVER_SETTINGS, journal=None):
    # Each adapter reads the shared count when its driver starts. Journal the
    # field before changing it so the existing desktop watchdog can undo it.
    journal = journal or PATH.with_name("driver-count-recovery")
    restore_driver_count(path, journal)
    if not path.exists():
        yield
        return
    with path.open("rb") as stream:
        field = MONITOR_COUNT.search(stream.read())
    if not field or len(field[1]) > 10:
        raise RuntimeError("Could not locate the Virtual Display Driver monitor count.")
    original = field[1]
    if int(original) == 1:
        yield
        return
    with tempfile.NamedTemporaryFile(dir=journal.parent, delete=False) as record:
        record.write(original)
        temp = Path(record.name)
    try:
        os.replace(temp, journal)
    finally:
        temp.unlink(missing_ok=True)
    try:
        with path.open("r+b", buffering=0) as stream:
            stream.seek(field.start(1))
            if stream.read(len(original)) != original:
                raise RuntimeError("Virtual Display Driver settings changed during startup.")
            stream.seek(field.start(1))
            stream.write(b"1".ljust(len(original)))
        yield
    finally:
        restore_driver_count(path, journal)


def monitor_id(name, *, detached=False):
    # Inactive monitors can precede the attached target in GDI's enumeration.
    # Only detached-source probes may use inactive IDs, and only as a veto.
    inactive = set()
    index = 0
    while True:
        try:
            device = win32api.EnumDisplayDevices(name, index, 1)
        except pywintypes.error as error:
            if not detached or error.winerror not in (0, 259):
                raise
            return None, inactive
        identity = (device.DeviceID or "").strip().casefold()
        if device.StateFlags & 1:
            if not identity:
                raise DisplayTransitionError(f"Windows has not identified the monitor on {name}.")
            return (identity, inactive) if detached else identity
        if identity:
            inactive.add(identity)
        index += 1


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


def desktop_cursor(timeout=60):
    """Get the pointer on the input desktop, allowing for sign-in and secure desktop transitions."""
    deadline = time.monotonic() + timeout if timeout is not None else None
    waiting = False
    while True:
        try:
            return win32api.GetCursorPos()
        except pywintypes.error as error:
            if error.winerror != 5 or (deadline is not None and time.monotonic() >= deadline):
                raise
            if not waiting:
                print("Waiting for access to the Windows input desktop.", flush=True)
                waiting = True
            time.sleep(.5)


def write(output, groups, physical, pointer):
    record = {"id": uuid.uuid4().hex, "monitor": monitor_id(output), "groups": list(groups),
              "mode": {key: getattr(physical, key) for key in MODE_FIELDS}, "pointer": list(pointer)}
    write_record(PATH, record)


def physical_path():
    return PATH.with_name("physical-displays-recovery.json")


def write_record(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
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
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    login_recovery(True)
    # The child needs no webcam or compositor. The mutex prevents competing restores.
    subprocess.Popen([sys.executable, "-E", "-s", "-B", str(Path(__file__).with_name("desktop_session.py")),
                      "--watch", str(os.getpid()), record["id"]], creationflags=subprocess.CREATE_NO_WINDOW)


def clear_record(path):
    path.unlink(missing_ok=True)
    if not PATH.exists() and not physical_path().exists():
        login_recovery(False)


def restore_physical_displays(session):
    retry_display_transition(_restore_physical_displays, session)


def _restore_physical_displays(session):
    path = physical_path()
    if not path.exists():
        return
    record = json.loads(path.read_text(encoding="utf-8"))
    displays = record["displays"]
    saved_by_id = {item["monitor"].strip().casefold(): item for item in displays}
    if (len(saved_by_id) != len(displays) or "" in saved_by_id
            or sum(bool(item["primary"]) for item in displays) != 1):
        raise DisplayTransitionError("The saved physical display identities are ambiguous.")

    def resolve():
        devices = session.adapters()
        groups = session.virtual_groups(devices)
        virtual = {name.casefold() for names in groups.values() for name in names}
        active = session.displays()
        names = {}
        sources = set()
        by_key = {}
        hints = {}
        for device in devices:
            name = device.DeviceName
            if name.casefold() in virtual:
                continue
            if name.casefold() in sources:
                raise DisplayTransitionError(f"Duplicate physical display source: {name}.")
            sources.add(name.casefold())
            key = (getattr(device, "DeviceKey", None) or "").strip().casefold()
            if key:
                by_key.setdefault(key, []).append(name)
            identity, inactive = monitor_id(name, detached=True)
            if identity:
                if identity in names:
                    raise DisplayTransitionError(f"Duplicate physical monitor identity on {name}.")
                names[identity] = name
            elif name not in active and not (getattr(device, "StateFlags", 0) & 1):
                hints[name] = inactive
            else:
                raise DisplayTransitionError(f"Windows has not identified the active monitor on {name}.")

        # Reserve all confirmed IDs first. A reused source key must never
        # override a different live ID, even for a former primary.
        pending = []
        for identity, saved in saved_by_id.items():
            if identity in names:
                name = names[identity]
            else:
                key = (saved.get("source_key") or "").strip().casefold()
                candidates = by_key.get(key, [])
                if len(candidates) != 1 or candidates[0] not in hints or hints[candidates[0]] - {identity}:
                    raise DisplayTransitionError("Reconnect the original physical monitors to restore your desktop arrangement.")
                name = candidates[0]
            if name not in active:
                if name in pending:
                    raise DisplayTransitionError(f"Multiple saved monitors resolve to {name}.")
                pending.append(name)
        return active, names, pending

    active, names, pending = resolve()
    if pending:
        # Extend beside a confirmed physical desktop, never moving it or
        # choosing a new primary until the activated IDs can be verified.
        anchors = [name for identity, name in names.items() if identity in saved_by_id and name in active]
        if not any(active[name]["Flags"] & 1 for name in anchors):
            raise DisplayTransitionError("Restore the active physical primary before extending the desktop.")
        bounds = [win32api.EnumDisplaySettings(name, -1) for name in active]
        edge = max(bounds, key=lambda mode: mode.Position_x + mode.PelsWidth)
        right = edge.Position_x + edge.PelsWidth
        probes = []
        for name in pending:
            mode = win32api.EnumDisplaySettings(name, 0)
            if mode.PelsWidth <= 0 or mode.PelsHeight <= 0:
                raise DisplayTransitionError(f"No usable activation mode for {name}.")
            mode.Position_x, mode.Position_y = right, edge.Position_y
            mode.Fields = win32con.DM_POSITION | win32con.DM_PELSWIDTH | win32con.DM_PELSHEIGHT
            right += mode.PelsWidth
            probes.append((name, mode))
        for name, mode in probes:
            session.stage(name, mode, False)
        session.commit()
        active, names, pending = resolve()
        if pending:
            raise DisplayTransitionError("Waiting for Windows to confirm the activated physical monitors.")

    expected = {}
    for identity, saved in sorted(saved_by_id.items(), key=lambda pair: not pair[1]["primary"]):
        name = names[identity]
        mode = win32api.EnumDisplaySettings(name, 0)
        for key in MODE_FIELDS:
            setattr(mode, key, saved["mode"][key])
        mode.Fields |= RESTORE_FIELDS
        expected[name] = (mode, saved["primary"])
    for name, (mode, primary) in expected.items():
        session.stage(name, mode, primary)
    session.commit()
    active = session.displays()
    for identity, saved in saved_by_id.items():
        name = names[identity]
        try:
            confirmed = name in active and monitor_id(name) == identity
        except pywintypes.error as error:
            raise DisplayTransitionError(f"Windows has not confirmed the monitor on {name}.") from error
        if not confirmed or bool(active[name]["Flags"] & 1) != saved["primary"]:
            raise DisplayTransitionError("Windows did not restore the original physical display arrangement.")
        verify_mode(name, expected[name][0])
    clear_record(path)


@contextmanager
def isolate_physical_displays(session):
    current = session.displays()
    if physical_path().exists():
        record = json.loads(physical_path().read_text(encoding="utf-8"))
        record["id"] = uuid.uuid4().hex
        write_record(physical_path(), record)
        try:
            yield
        finally:
            if PATH.exists():
                restore(session)
            restore_physical_displays(session)
        return
    groups = session.virtual_groups()
    virtual = {name for names in groups.values() for name in names}
    physical = current.keys() - virtual
    if len(physical) <= 1:
        yield
        return
    primary = next((name for name in physical if current[name]["Flags"] & 1), None)
    if primary is None or current.keys() & virtual:
        raise RuntimeError("Restore the physical primary display before starting VRM.")
    preference = PATH.with_name("physical-output.json")
    preferred = json.loads(preference.read_text(encoding="utf-8")) if preference.exists() else None
    output = next((name for name in physical if preferred and monitor_id(name) == preferred), primary)
    record = {"id": uuid.uuid4().hex, "output": monitor_id(output), "displays": []}
    source_keys = {device.DeviceName: device.DeviceKey for device in session.adapters()}
    for name in sorted(physical):
        mode = win32api.EnumDisplaySettings(name, -1)
        record["displays"].append({"monitor": monitor_id(name), "primary": name == primary,
                                   "source_key": source_keys[name],
                                   "mode": {key: getattr(mode, key) for key in MODE_FIELDS}})
    if len({item["monitor"] for item in record["displays"]}) != len(physical):
        raise DisplayTransitionError("Cannot isolate displays with duplicate physical monitor identities.")
    write_record(physical_path(), record)
    try:
        if output != primary:
            mode = win32api.EnumDisplaySettings(output, -1)
            mode.Position_x = mode.Position_y = 0
            mode.Fields |= win32con.DM_POSITION
            session.stage(output, mode, True)
        for name in sorted(physical - {output}):
            session.detach(name)
        session.commit()
        if set(session.displays()) != {output}:
            raise RuntimeError("Windows could not temporarily disable the additional physical displays.")
        print("Temporarily disabled additional physical displays for VRM.", flush=True)
        yield
    finally:
        if PATH.exists():
            restore(session)
        restore_physical_displays(session)


def restore(session, windows=(), *, keep_virtual=False, retain_record=False):
    restore_driver_count(DRIVER_SETTINGS, PATH.with_name("driver-count-recovery"))
    applying = False

    def attempt():
        nonlocal applying
        accept_existing = not applying
        applying = True
        _restore(session, windows, keep_virtual=keep_virtual, retain_record=retain_record, accept_existing=accept_existing)

    retry_display_transition(attempt)


def _restore(session, windows, *, keep_virtual, retain_record, accept_existing):
    if not PATH.exists():
        return
    record = json.loads(PATH.read_text(encoding="utf-8"))
    # The outer snapshot identifies the physical primary even when an older
    # journal was written using an inactive monitor returned first by GDI.
    outer = None
    if physical_path().exists():
        outer = json.loads(physical_path().read_text(encoding="utf-8"))
        record["monitor"] = outer.get("output") or next(saved["monitor"] for saved in outer["displays"] if saved["primary"])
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
        raise DisplayTransitionError("Reconnect the physical monitor used to start VRM, then choose Restore physical desktop.")
    owned = set(record["groups"]) | set(session.persistent_groups(groups, slots=session.ALL_SIDE_SLOTS))
    # Setup may have registered the dedicated center adapter after the snapshot.
    owned.update(session.persistent_groups(groups, slots=(session.PERSISTENT_CENTER_SLOT,)))
    sources = {name for key in owned for name in groups.get(key, ())}
    virtual_sources = set(sources)
    active = session.displays()
    extra = set(active) - sources - {output}
    if outer and extra:
        saved_sides = {saved["monitor"] for saved in outer["displays"] if saved["monitor"] != record["monitor"]}
        for name in extra.copy():
            if name not in virtual and monitor_id(name) in saved_sides:
                sources.add(name)
                extra.remove(name)
    if extra:
        # An already-restored physical desktop may have been reconfigured by the
        # user since an older VRM session exited. Keep that newer arrangement.
        known_physical = {device.DeviceName for device in devices} - virtual
        if (accept_existing and output in active and active[output].get("Flags", 0) & 1
                and set(active) <= known_physical):
            if not (keep_virtual or retain_record):
                clear_record(PATH)
            return
        if extra - known_physical or outer:
            raise RuntimeError("An additional display is active. Disconnect it and retry desktop recovery.")
    mode = win32api.EnumDisplaySettings(output, 0)
    for key in MODE_FIELDS:
        setattr(mode, key, record["mode"][key])
    if keep_virtual:
        sources -= virtual_sources
    original = {name: win32api.EnumDisplaySettings(name, -1) for name in sources & set(active)}
    mode.Fields |= RESTORE_FIELDS
    session.restore_session(output, mode, original, windows, tuple(record["pointer"]))
    # PnP can re-enable owned heads, change their GDI names, or reset the
    # physical mode after commit. Retry from fresh identities in each case.
    active = session.displays()
    allowed = extra.copy()
    if keep_virtual:
        groups = session.virtual_groups()
        allowed.update(name for key in owned for name in groups.get(key, ()))
    physical = active.keys() - allowed
    if len(physical) != 1:
        raise DisplayTransitionError(f"Windows has not restored the physical primary display. Active displays: {list(active)}")
    name = next(iter(physical))
    if monitor_id(name) != record["monitor"] or (not keep_virtual and not active[name]["Flags"] & 1):
        raise DisplayTransitionError("Windows has not restored the selected physical primary display.")
    if not keep_virtual:
        verify_mode(name, mode)
        if not retain_record:
            clear_record(PATH)


def verify_mode(output, expected):
    actual = win32api.EnumDisplaySettings(output, -1)
    for key in ("Position_x", "Position_y", "PelsWidth", "PelsHeight", "DisplayOrientation", "DisplayFrequency"):
        if getattr(actual, key) != getattr(expected, key):
            raise DisplayTransitionError(f"Windows did not restore {key} on {output}: expected {getattr(expected, key)}, "
                                         f"got {getattr(actual, key)}. Recovery was saved for retry.")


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


@contextmanager
def session_guard(session, args, startup=None):
    """Recover under the session mutex, then yield a stop event for an interactive launch."""
    watching = args[:1] == ["--watch"]
    restoring = args == ["--restore"]
    at_login = args == ["--recover-pending"]
    sign_in = "--sign-in" in args
    if watching:
        wait_for_host(int(args[1]))
    if sign_in or at_login:
        # Auto sign-in can leave Windows locked until the user arrives. Wait
        # before taking the mutex or touching windows and display topology.
        desktop_cursor(timeout=None)

    with ExitStack() as cleanup:
        mutex = win32event.CreateMutex(None, False, MUTEX)
        cleanup.callback(mutex.Close)
        stop = win32event.CreateEvent(None, True, False, STOP)
        cleanup.callback(stop.Close)
        # At sign-in, RunOnce may already be restoring the interrupted session.
        # Let it finish before the scheduled workspace launch takes ownership.
        result = win32event.WaitForSingleObject(mutex, 60000 if sign_in else 0)
        if result == win32event.WAIT_TIMEOUT and restoring:
            win32event.SetEvent(stop)
            result = win32event.WaitForSingleObject(mutex, 30000)
        if result not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
            if watching or at_login or sign_in:
                yield None
                return
            raise RuntimeError("A VRM session is still running. Close it or use Restore physical desktop.")
        cleanup.callback(win32event.ReleaseMutex, mutex)
        if watching and not any(path.exists() and json.loads(path.read_text(encoding="utf-8"))["id"] == args[2]
                                for path in (PATH, physical_path())):
            yield None
            return
        win32event.ResetEvent(stop)
        if startup and not (watching or restoring or at_login):
            cleanup.enter_context(startup())
        try:
            restore(session)
            resume_isolated = False
            if not (watching or restoring or at_login) and physical_path().exists():
                record = json.loads(physical_path().read_text(encoding="utf-8"))
                current = session.displays()
                if len(current) == 1:
                    name, info = next(iter(current.items()))
                    resume_isolated = bool(info["Flags"] & 1 and monitor_id(name) == record.get("output"))
            if not resume_isolated:
                restore_physical_displays(session)
        except Exception as error:
            # Windows removes RunOnce before invoking it. A disconnected monitor
            # or rejected display change must leave a path to recovery at next login.
            if at_login and (PATH.exists() or physical_path().exists()):
                try:
                    login_recovery(True)
                except OSError as registry_error:
                    error.add_note(f"Could not rearm login recovery: {registry_error}")
            raise
        if watching or restoring or at_login:
            yield None
        else:
            with isolate_physical_displays(session):
                yield stop
