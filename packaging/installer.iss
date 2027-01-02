; Engel user-level Windows x64 installer (Inno Setup 6)
; Upgrades replace program files only; user data under %LOCALAPPDATA%\Engel is preserved.

#ifndef AppVersion
  #define AppVersion "1.2.0"
#endif
#ifndef SourceRoot
  #define SourceRoot ".."
#endif
#ifndef StageDir
  #define StageDir "..\dist\stage-installed\Engel"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif

[Setup]
AppId={{D9C1E8A4-6F2B-4E19-9A37-8B5D41C2E120}
AppName=Engel
AppVersion={#AppVersion}
AppPublisher=Engel Project
AppPublisherURL=https://github.com/Proletariat-1976/Engel
AppSupportURL=https://github.com/Proletariat-1976/Engel
DefaultDirName={localappdata}\Programs\Engel
DefaultGroupName=Engel
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile={#SourceRoot}\frontend\favicon.ico
UninstallDisplayIcon={app}\frontend\favicon.ico
UninstallDisplayName=Engel {#AppVersion}
OutputDir={#OutputDir}
OutputBaseFilename=Engel-Setup-x64
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式（Create desktop shortcut）"; GroupDescription: "快捷方式："

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Engel"; Filename: "{app}\runtime\pythonw.exe"; Parameters: "-E -s -B -X utf8 -m app.main"; WorkingDir: "{app}"; IconFilename: "{app}\frontend\favicon.ico"
Name: "{group}\Engel（排错控制台）"; Filename: "{app}\Debug.bat"; WorkingDir: "{app}"; IconFilename: "{app}\frontend\favicon.ico"
Name: "{group}\卸载 Engel"; Filename: "{uninstallexe}"
Name: "{userdesktop}\Engel"; Filename: "{app}\runtime\pythonw.exe"; Parameters: "-E -s -B -X utf8 -m app.main"; WorkingDir: "{app}"; IconFilename: "{app}\frontend\favicon.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\runtime\pythonw.exe"; Parameters: "-E -s -B -X utf8 -m app.main"; WorkingDir: "{app}"; Description: "启动 Engel"; Flags: nowait postinstall skipifsilent
