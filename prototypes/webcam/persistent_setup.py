"""One-time installation or removal of VRM's root-enumerated side adapters."""
import subprocess
import sys
import time
import pywintypes
import win32event
import win32process
from win32com.shell import shell, shellcon

import desktop_session as s


def helper_path():
    return s.HERE.parents[1] / "bin/VrmPersistentAdapters.exe"


def run_helper(action):
    try:
        process = shell.ShellExecuteEx(fMask=shellcon.SEE_MASK_NOCLOSEPROCESS, lpVerb="runas",
                                       lpFile=str(helper_path()), lpParameters=action, nShow=0)["hProcess"]
    except pywintypes.error as error:
        if error.winerror == 1223:
            raise SystemExit("Windows canceled the administrator prompt. Setup did not run.") from None
        raise
    try:
        win32event.WaitForSingleObject(process, win32event.INFINITE)
        code = win32process.GetExitCodeProcess(process)
        if code == 3010:
            raise RuntimeError("Windows requires a restart. Restart the PC, then run adapter setup again.")
        if code:
            raise RuntimeError(f"Adapter {action} failed (Windows code 0x{code:08x}).")
    finally:
        process.Close()


def wait_for_adapters(expected, original_group):
    deadline = time.monotonic() + 60
    stable = None
    previous = None
    while time.monotonic() < deadline:
        groups = s.virtual_groups()
        keys = s.persistent_groups(groups)
        if len(keys) == expected and set(groups) - set(keys) == {original_group} and all(groups.values()):
            if stable is None or previous != groups:
                stable = time.monotonic()
            if time.monotonic() - stable >= 3:
                return
        else:
            stable = None
        previous = groups
        time.sleep(.3)
    raise RuntimeError("The requested display adapters did not finish enumerating. Check Device Manager.")


def restore_physical(output, physical_id, original, original_group):
    groups = s.virtual_groups()
    active = s.displays()
    if output not in active or s.recovery.monitor_id(output) != physical_id:
        raise RuntimeError("The original physical monitor changed during setup. Inspect the current topology.")
    # GDI names can change during enumeration. Resolve current names from adapter identity.
    keys = {original_group, *s.persistent_groups(groups)}
    owned = {name for key in keys for name in groups.get(key, ())}
    if set(active) - {output} - owned:
        raise RuntimeError("Another display appeared during setup. Inspect the current topology.")
    if len(active) > 1:
        s.stage(output, original, True)
        for name in owned.intersection(active):
            s.detach(name)
        s.commit()
    if set(s.displays()) != {output}:
        raise RuntimeError("Could not restore the physical-only desktop.")


def configure(action):
    groups = s.virtual_groups()
    keys = s.persistent_groups(groups)
    base = set(groups) - set(keys)
    if action == "remove" and not groups:
        # Disabled adapters have no GDI outputs but their device registrations still exist.
        run_helper(action)
        print("VRM side adapter registrations removed.", flush=True)
        return
    output = s.physical_output(s.displays(), groups)
    original = s.api.EnumDisplaySettings(output, -1)
    physical_id = s.recovery.monitor_id(output)
    if len(base) != 1:
        raise RuntimeError("Expected one original Virtual Display Driver and no temporary adapters.")
    original_group = base.pop()
    expected = len(s.PERSISTENT_SIDE_SLOTS) if action == "install" else 0
    if action == "install" and len(keys) == expected and all(groups.values()):
        if subprocess.run([helper_path(), "verify-sides"]).returncode == 0:
            print(f"All {expected} requested persistent VRM side adapters are already configured.")
            return
    try:
        # Removal also checks registered nodes that have no GDI output yet.
        run_helper(action)
        wait_for_adapters(expected, original_group)
        if action == "install":
            code = subprocess.run([helper_path(), "verify-sides"]).returncode
            if code:
                raise RuntimeError(f"Adapter health verification failed (Windows code 0x{code:08x}).")
    finally:
        restore_physical(output, physical_id, original, original_group)
    print(f"Verified {expected} persistent VRM adapters. Physical desktop restored.", flush=True)


def main(action):
    mutex = win32event.CreateMutex(None, False, s.recovery.MUTEX)
    try:
        result = win32event.WaitForSingleObject(mutex, 0)
        if result not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
            raise RuntimeError("Close the VRM workspace before configuring its adapters.")
        try:
            if action == "disconnect-legacy":
                active = s.displays()
                virtual = {name for names in s.virtual_groups().values() for name in names}
                if active.keys() & virtual:
                    s.recovery.restore(s)
                    if s.displays().keys() & virtual:
                        raise RuntimeError("Detach active virtual displays in Windows Display Settings before disconnecting them.")
                run_helper(action)
                print("VRM virtual monitors disconnected.", flush=True)
            else:
                configure(action)
        finally:
            win32event.ReleaseMutex(mutex)
    finally:
        mutex.Close()


if __name__ == "__main__":
    if sys.argv[1:] not in (["install"], ["remove"], ["disconnect-legacy"]):
        raise SystemExit("Specify install, remove, or disconnect-legacy.")
    main(sys.argv[1])
