[Setup]
AppId={{3656607B-F4EB-426F-A360-64A33609FF42}
AppName=VRM Workspace
AppVersion={#Version}
VersionInfoVersion={#Version}.0
AppPublisher=VRM
DefaultDirName={autopf}\VRM Workspace
DefaultGroupName=VRM Workspace
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
MinVersion=10.0.26100
PrivilegesRequired=admin
OutputDir={#Out}
OutputBaseFilename={#SetupName}
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
AppMutex=Local\VRMWorkspaceSession
SignTool=vrm
SignedUninstaller=yes
UninstallDisplayIcon={app}\assets\vrm-workspace.ico
SetupIconFile={#Payload}\assets\vrm-workspace.ico
CloseApplications=no
ChangesAssociations=no

[Files]
; PrepareToInstall extracts this first. Keep it at the start of the solid stream.
Source: "{#Redist}"; Flags: dontcopy
Source: "{#Payload}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\VRM Hybrid mode"; Filename: "{app}\python\pythonw.exe"; Parameters: "-EsB ""{app}\prototypes\webcam\workspace.py"" --hybrid-mode"; IconFilename: "{app}\assets\vrm-workspace.ico"
Name: "{group}\VRM Window mode"; Filename: "{app}\python\pythonw.exe"; Parameters: "-EsB ""{app}\prototypes\webcam\workspace.py"" --window-mode"; IconFilename: "{app}\assets\vrm-workspace.ico"
Name: "{group}\VRM Workspace"; Filename: "{app}\python\pythonw.exe"; Parameters: "-EsB ""{app}\prototypes\webcam\workspace.py"""; IconFilename: "{app}\assets\vrm-workspace.ico"
Name: "{group}\Restore physical desktop"; Filename: "{app}\python\pythonw.exe"; Parameters: "-EsB ""{app}\prototypes\webcam\workspace.py"" --restore"; IconFilename: "{app}\assets\vrm-workspace.ico"

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var Code: Integer;
begin
  Result := '';
  ExtractTemporaryFile('vc_redist.x64.exe');
  if not Exec(ExpandConstant('{tmp}\vc_redist.x64.exe'), '/install /quiet /norestart', '', SW_HIDE,
              ewWaitUntilTerminated, Code) then
    Result := 'Could not start Microsoft Visual C++ runtime setup.'
  else if Code = 3010 then NeedsRestart := True
  else if (Code <> 0) and (Code <> 1638) then
    Result := Format('Microsoft Visual C++ runtime setup returned %d.', [Code]);
end;

function InitializeUninstall(): Boolean;
begin
  Result := False;
  if CheckForMutexes('Local\VRMWorkspaceSession') then begin
    MsgBox('Close VRM Workspace before uninstalling.', mbError, MB_OK);
    exit;
  end;
  if FileExists(ExpandConstant('{localappdata}\VRM\desktop-recovery.json')) then begin
    MsgBox('Choose Restore physical desktop in Start, then retry uninstall.', mbError, MB_OK);
    exit;
  end;
  Result := True;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var Code: Integer;
begin
  if (CurStep = ssPostInstall) and FileExists(ExpandConstant('{sys}\VrmDisplayAdapterService.exe')) then
    if not Exec(ExpandConstant('{app}\bin\VrmPersistentAdapters.exe'), 'install-service-owned', '', SW_HIDE,
                ewWaitUntilTerminated, Code) or (Code <> 0) then
      RaiseException(Format('Windows could not update the VRM display service (%d).', [Code]));
end;

procedure RemoveSignInTasks();
var Scheduler, Folder, Tasks, Task, Actions, Action: Variant;
    I, ActionCount: Integer;
    Name, TaskXml: String;
begin
  Scheduler := CreateOleObject('Schedule.Service');
  Scheduler.Connect();
  Folder := Scheduler.GetFolder('\');
  Tasks := Folder.GetTasks(0);
  for I := Tasks.Count downto 1 do begin
    Task := Tasks.Item(I);
    Name := Task.Name;
    if Pos('VRM Workspace - S-1-', Name) = 1 then begin
      Actions := Task.Definition.Actions;
      ActionCount := Actions.Count;
      TaskXml := Task.Xml;
      if (ActionCount = 1) and (Pos('<Exec>', TaskXml) > 0) then begin
        Action := Actions.Item(1);
        if CompareText(Action.Path, ExpandConstant('{app}\python\pythonw.exe')) = 0 then
          Folder.DeleteTask(Name, 0);
      end;
    end;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var Code: Integer;
    Link: Variant;
    Shortcut: String;
begin
  if CurUninstallStep <> usUninstall then exit;
  RemoveSignInTasks();
  if not Exec(ExpandConstant('{app}\bin\VrmPersistentAdapters.exe'), 'remove-service', '', SW_HIDE,
              ewWaitUntilTerminated, Code) or (Code <> 0) then
    RaiseException(Format('Windows could not remove the VRM display service (%d).', [Code]));
  if not Exec(ExpandConstant('{app}\bin\VrmPersistentAdapters.exe'), 'uninstall', '', SW_HIDE,
              ewWaitUntilTerminated, Code) or (Code <> 0) then
    RaiseException(Format('Windows could not remove the VRM adapters (%d). Repair and retry.', [Code]));
  Shortcut := ExpandConstant('{userstartup}\VRM.lnk');
  if FileExists(Shortcut) then begin
    Link := CreateOleObject('WScript.Shell');
    Link := Link.CreateShortcut(Shortcut);
    if CompareText(Link.TargetPath, ExpandConstant('{app}\python\pythonw.exe')) = 0 then
      DeleteFile(Shortcut);
  end;
end;
