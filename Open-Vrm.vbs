Option Explicit

Dim shell, files, root, env, command, exitCode, logDir, logPath, stream, oldLog, signIn
signIn = ""
If WScript.Arguments.Count = 1 Then
    If WScript.Arguments(0) = "--sign-in" Then signIn = " -SignIn"
End If
Set shell = CreateObject("WScript.Shell")
Set files = CreateObject("Scripting.FileSystemObject")
root = files.GetParentFolderName(WScript.ScriptFullName)
Set env = shell.Environment("Process")
logDir = files.BuildPath(env("LOCALAPPDATA"), "VRM")
EnsureFolder logDir
logDir = files.BuildPath(logDir, "logs")
EnsureFolder logDir
For Each oldLog In files.GetFolder(logDir).Files
    If Left(LCase(oldLog.Name), 8) = "session-" And LCase(files.GetExtensionName(oldLog.Name)) = "log" Then
        If oldLog.DateLastModified < DateAdd("d", -14, Now) Then
            On Error Resume Next
            oldLog.Delete
            On Error GoTo 0
        End If
    End If
Next
logPath = files.BuildPath(logDir, "session-" & files.GetBaseName(files.GetTempName) & ".log")
Set stream = files.CreateTextFile(logPath, False)
stream.WriteLine Now & "  Starting VRM with persistent adapters"
stream.Close

' Expand paths in cmd only after it parses redirection and shell metacharacters.
env("VRM_LAUNCH_PS") = files.BuildPath(env("SystemRoot"), "System32\WindowsPowerShell\v1.0\powershell.exe")
env("VRM_LAUNCH_SCRIPT") = files.BuildPath(root, "Start-VrmWebcam.ps1")
env("VRM_LAUNCH_LOG") = logPath
command = Quote(env("ComSpec")) & " /d /v:on /s /c " & Quote( _
    Quote("!VRM_LAUNCH_PS!") & " -NoLogo -NoProfile -NonInteractive -File " & _
    Quote("!VRM_LAUNCH_SCRIPT!") & " -PersistentAdapters" & signIn & " >>" & Quote("!VRM_LAUNCH_LOG!") & " 2>&1")

exitCode = shell.Run(command, 0, True)
Set stream = files.OpenTextFile(logPath, 8)
stream.WriteLine Now & "  VRM exited with code " & exitCode
stream.Close
If exitCode <> 0 And signIn = "" Then
    MsgBox "VRM exited with code " & exitCode & "." & vbCrLf & _
        "Session log:" & vbCrLf & logPath, _
        vbExclamation, "VRM"
End If
WScript.Quit exitCode

Sub EnsureFolder(path)
    On Error Resume Next
    files.CreateFolder path
    On Error GoTo 0
    If Not files.FolderExists(path) Then Err.Raise 76, "VRM", "Could not create " & path
End Sub

Function Quote(value)
    Quote = Chr(34) & value & Chr(34)
End Function
