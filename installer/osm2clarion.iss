; SPDX-License-Identifier: GPL-3.0-or-later
; Inno Setup 6 script for osm2clarion desktop GUI (Windows).

#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif

#ifndef StageDir
  #define StageDir "stage"
#endif

[Setup]
AppId={{8D6E8F64-2B8D-4E53-9F4C-8C4D5A9D3F10}
AppName=osm2clarion
AppVersion={#AppVersion}
AppPublisher=osm2clarion
AppPublisherURL=https://github.com/albertbm/osm2clarion
DefaultDirName={autopf}\osm2clarion
DefaultGroupName=osm2clarion
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
SetupIconFile=..\assets\osm2clarion.ico
WizardImageFile=wizard_large.bmp
WizardSmallImageFile=wizard_small.bmp
LicenseFile=EULA.txt
OutputDir=..\dist
OutputBaseFilename=osm2clarion-Setup-{#AppVersion}
UninstallDisplayIcon={app}\osm2clarion.exe
VersionInfoCompany=osm2clarion
VersionInfoDescription=osm2clarion Setup
VersionInfoProductName=osm2clarion
VersionInfoTextVersion={#AppVersion}
VersionInfoCopyright=GPL-3.0-or-later / ODbL-1.0

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "portuguese"; MessagesFile: "compiler:Languages\Portuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#StageDir}\osm2clarion.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#StageDir}\python\*"; DestDir: "{app}\python"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\osm2clarion\*"; DestDir: "{app}\osm2clarion"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\osm2clarion"; Filename: "{app}\osm2clarion.exe"; IconFilename: "{app}\osm2clarion.exe"; IconIndex: 0
Name: "{autodesktop}\osm2clarion"; Filename: "{app}\osm2clarion.exe"; IconFilename: "{app}\osm2clarion.exe"; IconIndex: 0; Tasks: desktopicon

[Run]
Filename: "{app}\osm2clarion.exe"; Description: "{cm:LaunchProgram,osm2clarion}"; Flags: nowait postinstall skipifsilent
