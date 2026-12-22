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
OutputDir={#Out}
OutputBaseFilename=PinDown-{#Version}-setup

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "zh"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#Source}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\PinDown"; Filename: "{app}\PinDown.exe"
Name: "{autodesktop}\PinDown"; Filename: "{app}\PinDown.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\PinDown.exe"; Description: "{cm:LaunchProgram,PinDown}"; Flags: nowait postinstall
