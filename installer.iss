; The Windows installer. Built by package.ps1 with Inno Setup.
; Installs for the current user, so Windows does not ask for an administrator.
[Setup]
AppId={{7D0B7C5E-3C55-4B8E-9C53-1E0C5B0F5A21}
AppName=PinDown
AppVersion={#Version}
AppVerName=PinDown {#Version}
AppPublisher=PinDown
AppPublisherURL=https://github.com/ELjagi623/PinDown
VersionInfoVersion={#Version}
DefaultDirName={localappdata}\Programs\PinDown
DisableDirPage=auto
DisableProgramGroupPage=yes
DisableReadyPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile=app\ui\icon.ico
UninstallDisplayIcon={app}\PinDown.exe
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
; Closing the window only hides PinDown, so a running one is ended. Downloads continue at the next start.
CloseApplications=force
RestartApplications=no
Uninstallable=not Portable
OutputDir={#Out}
OutputBaseFilename=PinDown-{#Version}-setup

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "zh"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Check: not Updating

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#Source}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\PinDown"; Filename: "{app}\PinDown.exe"; Check: not Portable
Name: "{autodesktop}\PinDown"; Filename: "{app}\PinDown.exe"; Tasks: desktopicon

; PinDown writes this itself when it is to start with Windows. It leaves together with the program.
[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "PinDown"; Flags: uninsdeletevalue dontcreatekey; Check: not Portable
; The pindown: links of the browser extension start PinDown, see app\scheme.py. PinDown writes these at each start as well;
; an installed copy keeps them before a portable one.
Root: HKCU; Subkey: "Software\Classes\pindown"; ValueType: string; ValueData: "URL:PinDown"; Flags: uninsdeletekey; Check: not Portable
Root: HKCU; Subkey: "Software\Classes\pindown"; ValueType: string; ValueName: "URL Protocol"; ValueData: ""; Check: not Portable
Root: HKCU; Subkey: "Software\Classes\pindown\DefaultIcon"; ValueType: string; ValueData: "{app}\PinDown.exe,0"; Check: not Portable
Root: HKCU; Subkey: "Software\Classes\pindown\shell\open\command"; ValueType: string; ValueData: """{app}\PinDown.exe"" --link"; Check: not Portable

[Run]
Filename: "{app}\PinDown.exe"; Description: "{cm:LaunchProgram,PinDown}"; Flags: nowait postinstall

; PinDown starts this installer by itself with /UPDATE=1, and with /PORTABLE=1 when it was only unpacked, not installed.
[Code]
var Installed: Boolean;

function Updating: Boolean;
begin
  Result := ExpandConstant('{param:UPDATE|0}') = '1';
end;

function Portable: Boolean;
begin
  Result := ExpandConstant('{param:PORTABLE|0}') = '1';
end;

{ PinDown saves its downloads while it closes. Give it time for that. }
procedure WaitUntilClosed;
var I: Integer;
begin
  for I := 1 to 150 do
    if CheckForMutexes('PinDown.Running') then Sleep(200) else Break;
end;

function InitializeSetup: Boolean;
begin
  if Updating then WaitUntilClosed;
  Result := True;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssDone then Installed := True;
end;

{ An update that did not work must not leave the user without PinDown. }
procedure DeinitializeSetup;
var Code: Integer; Old: String;
begin
  Old := ExpandConstant('{param:DIR|}') + '\PinDown.exe';
  if Updating and not Installed and FileExists(Old) then
    Exec(Old, '', '', SW_SHOWNORMAL, ewNoWait, Code);
end;

function InitializeUninstall: Boolean;
var Code: Integer;
begin
  if CheckForMutexes('PinDown.Running') then begin
    Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM PinDown.exe', '', SW_HIDE, ewWaitUntilTerminated, Code);
    Sleep(1500);
  end;
  Result := True;
end;
