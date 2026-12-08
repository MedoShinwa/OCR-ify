; Inno Setup script: per-user installer for OCR-ify (no admin rights needed).
; Build the portable bundle first (build_portable.ps1), then:
;   iscc /DAppVersion=1.0.0 packaging\windows\OCR-ify.iss

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#ifndef BundleDir
  #define BundleDir "..\..\build\OCR-ify"
#endif

[Setup]
AppId={{8C5D1E3A-6F3B-4E7B-9A51-0C2F6B1D9E47}
AppName=OCR-ify
AppVersion={#AppVersion}
AppVerName=OCR-ify {#AppVersion}
AppPublisher=OCR-ify
DefaultDirName={localappdata}\Programs\OCR-ify
DefaultGroupName=OCR-ify
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\dist
OutputBaseFilename=OCR-ify-{#AppVersion}-setup
SetupIconFile=ocrify.ico
UninstallDisplayIcon={app}\OCR-ify.exe
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\OCR-ify"; Filename: "{app}\OCR-ify.exe"
Name: "{group}\OCR-ify (with console)"; Filename: "{app}\OCR-ify-console.bat"; IconFilename: "{app}\OCR-ify.exe"
Name: "{group}\Uninstall OCR-ify"; Filename: "{uninstallexe}"
Name: "{autodesktop}\OCR-ify"; Filename: "{app}\OCR-ify.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\OCR-ify.exe"; Description: "Start OCR-ify now"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; stop a running OCR-ify (only processes started from this install folder) so its files can be removed
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -Command ""Get-Process pythonw,python,llama-server -ErrorAction SilentlyContinue | Where-Object {{ $_.Path -like '{app}\*' } | Stop-Process -Force"""; Flags: runhidden; RunOnceId: "StopOCRify"

[UninstallDelete]
; models, caches, logs and settings live in {app}\data. Your converted PDFs (Documents\OCR-ify) are kept.
Type: filesandordirs; Name: "{app}\data"
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\python"
