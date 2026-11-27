#ifndef StageDir
  #error StageDir is required
#endif
#ifndef ReleaseVersion
  #define ReleaseVersion "0.1.0-alpha.1"
#endif
#ifndef OutputDir
  #error OutputDir is required
#endif
[Setup]
AppId={{1B9F447F-A2B6-4CCF-BEB5-88E55D2AFD4A}
AppName=YongLink
AppVersion={#ReleaseVersion}
VersionInfoProductTextVersion={#ReleaseVersion}
AppPublisher=YongLink
DefaultDirName={localappdata}\Programs\YongLink
DefaultGroupName=YongLink
PrivilegesRequired=lowest
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
MinVersion=10.0.22000
OutputDir={#OutputDir}
OutputBaseFilename=YongLink-{#ReleaseVersion}-win-x64-setup
SetupIconFile=..\desktop\assets\YongLink.ico
UninstallDisplayIcon={app}\YongLink.exe
WizardStyle=modern
Compression=lzma2/fast
SolidCompression=yes
AppMutex=Local\YongLink.Desktop.v1
CloseApplications=no
RestartApplications=no
DisableProgramGroupPage=no
AllowNoIcons=yes
SetupLogging=yes
UninstallLogging=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\YongLink"; Filename: "{app}\YongLink.exe"; WorkingDir: "{app}"; IconFilename: "{app}\assets\YongLink.ico"; AppUserModelID: "YongLink.Desktop"
Name: "{userdesktop}\YongLink"; Filename: "{app}\YongLink.exe"; WorkingDir: "{app}"; IconFilename: "{app}\assets\YongLink.ico"; AppUserModelID: "YongLink.Desktop"; Tasks: desktopicon

[Run]
Filename: "{app}\YongLink.exe"; Description: "{cm:LaunchProgram,YongLink}"; Flags: nowait postinstall skipifsilent unchecked
; No UninstallDelete entry for user data; Windows uninstall removes installed files only.
