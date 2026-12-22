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

function RecoveryAttributes(Path: String): LongWord;
  external 'GetFileAttributesW@kernel32.dll stdcall';

function MissingJournal(Path: String): Boolean;
var ErrorCode: Integer;
begin
  Result := False;
  if RecoveryAttributes(Path) <> $FFFFFFFF then exit;
  ErrorCode := DLLGetLastError;
  { Access denied or an unavailable volume is not proof of absence. }
  Result := (ErrorCode = 2) or (ErrorCode = 3);
end;

function RecoveryClear(LocalData: String): Boolean;
var Folder: String;
begin
  Folder := AddBackslash(LocalData) + 'VRM\';
  Result := MissingJournal(Folder + 'desktop-recovery.json') and
            MissingJournal(Folder + 'physical-displays-recovery.json') and
            MissingJournal(Folder + 'driver-count-recovery');
end;

function ProfilesClear(): Boolean;
const Profiles = 'SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList';
var Names: TArrayOfString;
    I: Integer;
    Root: String;
    Shell: Variant;
begin
  Result := False;
  if not RecoveryClear(ExpandConstant('{localappdata}')) then exit;
  { UAC may have switched to another account. Include unloaded profiles. }
  if not RegGetSubkeyNames(HKLM64, Profiles, Names) then exit;
  if GetArrayLength(Names) = 0 then exit;
  Shell := CreateOleObject('WScript.Shell');
  for I := 0 to GetArrayLength(Names) - 1 do begin
    if not RegQueryStringValue(HKLM64, Profiles + '\' + Names[I], 'ProfileImagePath', Root) then exit;
    Root := Shell.ExpandEnvironmentStrings(Root);
    if (Root = '') or (Pos('%', Root) <> 0) then exit;
    if not RecoveryClear(AddBackslash(Root) + 'AppData\Local') then exit;
  end;
  Result := True;
end;

function InitializeUninstall(): Boolean;
begin
  Result := False;
  if CheckForMutexes('Local\VRMWorkspaceSession') then begin
    SuppressibleMsgBox('Close VRM Workspace before uninstalling.', mbError, MB_OK, IDOK);
    exit;
  end;
  if not ProfilesClear() then begin
    Log('VRM recovery pending or profile inaccessible; uninstall blocked.');
    SuppressibleMsgBox('Sign in as the affected user and choose Restore physical desktop in Start. Verify profile access, then retry uninstall.', mbError, MB_OK, IDOK);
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
  if not InitializeUninstall() then
    RaiseException('VRM recovery or session state changed before uninstall.');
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
