"""Register VRM for the current user's interactive Windows sign-in."""
import os
from pathlib import Path
import subprocess
import winreg

import pywintypes
import win32api
import win32con
import win32security
from win32com.client import Dispatch
from win32com.shell import shell, shellcon


ROOT = Path(__file__).resolve().parents[2]
TASK_PREFIX = "VRM Workspace - "


def legacy_shortcut():
    return Path(shell.SHGetFolderPath(0, shellcon.CSIDL_STARTUP, None, 0)) / "VRM.lnk"


def scheduler():
    service = Dispatch("Schedule.Service")
    service.Connect()
    return service


def user_sid():
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        sid, _ = win32security.GetTokenInformation(token, win32security.TokenUser)
        return win32security.ConvertSidToStringSid(sid)
    finally:
        token.Close()


def find_task(folder, name):
    try:
        return folder.GetTask(name)
    except pywintypes.com_error as error:
        # IDispatch may wrap HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND) in EXCEPINFO.
        if error.hresult == -2147024894 or error.excepinfo and error.excepinfo[5] == -2147024894:
            return None
        raise


def enabled():
    if legacy_enabled():
        return True
    task = find_task(scheduler().GetFolder("\\"), TASK_PREFIX + user_sid())
    return task is not None and bool(task.Enabled)


def legacy_enabled():
    shortcut = legacy_shortcut()
    if not shortcut.is_file():
        return False
    key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, key) as settings:
                state, _ = winreg.QueryValueEx(settings, shortcut.name)
                if state and state[0] not in (2, 6):
                    return False
        except FileNotFoundError:
            pass
    return True


def launcher_command():
    python = ROOT / "python/pythonw.exe"
    if python.is_file():
        return python, ["-E", "-s", "-B", ROOT / "prototypes/webcam/workspace.py"]
    launcher = ROOT / "Open-Vrm.vbs"
    if not launcher.is_file():
        raise FileNotFoundError(launcher)
    return Path(os.environ["SystemRoot"]) / "System32/wscript.exe", [launcher]


def migrate_legacy():
    if not legacy_enabled():
        return
    link = Dispatch("WScript.Shell").CreateShortcut(str(legacy_shortcut()))
    executable, args = launcher_command()
    # Both previous launchers quoted their script path, even when it had no spaces.
    old_arguments = " ".join([*args[:-1], f'"{args[-1]}"'])
    if Path(link.TargetPath).resolve() == executable.resolve() and link.Arguments.casefold() == old_arguments.casefold():
        set_enabled(True)


def set_enabled(enable):
    service = scheduler()
    folder = service.GetFolder("\\")
    sid = user_sid()
    name = TASK_PREFIX + sid
    shortcut = legacy_shortcut()
    if not enable:
        if find_task(folder, name) is not None:
            folder.DeleteTask(name, 0)
        shortcut.unlink(missing_ok=True)
        return

    executable, args = launcher_command()
    task = service.NewTask(0)
    task.RegistrationInfo.Description = "Open the VRM workspace when this user signs in."
    task.Principal.UserId = sid
    task.Principal.LogonType = 3  # TASK_LOGON_INTERACTIVE_TOKEN
    task.Principal.RunLevel = 0  # TASK_RUNLEVEL_LUA
    task.Settings.DisallowStartIfOnBatteries = False
    task.Settings.StopIfGoingOnBatteries = False
    task.Settings.ExecutionTimeLimit = "PT0S"
    task.Settings.Priority = 5  # Normal process priority for the projector and tracker.
    task.Triggers.Create(9).UserId = sid  # TASK_TRIGGER_LOGON, no delay
    action = task.Actions.Create(0)  # TASK_ACTION_EXEC
    action.Path = str(executable)
    args.append("--sign-in")
    action.Arguments = subprocess.list2cmdline(args)
    action.WorkingDirectory = str(ROOT)
    folder.RegisterTaskDefinition(name, task, 6, sid, None, 3)  # TASK_CREATE_OR_UPDATE
    shortcut.unlink(missing_ok=True)
