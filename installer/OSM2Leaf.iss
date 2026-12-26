; SPDX-License-Identifier: GPL-3.0-or-later
; Inno Setup 6 script for OSM2Leaf QY8 Map Builder (zero-WSL2 Windows wizard).

#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif

#ifndef StageDir
  #define StageDir "stage"
#endif

[Setup]
AppId={{8D6E8F64-2B8D-4E53-9F4C-8C4D5A9D3F10}
AppName=OSM2Leaf QY8 Map Builder
AppVersion={#AppVersion}
AppPublisher=OSM2Leaf
AppPublisherURL=https://github.com/drrcastro/OSM2Leaf
DefaultDirName={autopf}\OSM2Leaf
DefaultGroupName=OSM2Leaf
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
SetupIconFile=..\assets\osm2leaf.ico
WizardImageFile=wizard_large.bmp
WizardSmallImageFile=wizard_small.bmp
LicenseFile=EULA.txt
OutputDir=..\dist
OutputBaseFilename=OSM2Leaf-Setup-{#AppVersion}
UninstallDisplayIcon={app}\OSM2LeafMapBuilder.exe
VersionInfoCompany=OSM2Leaf Community
VersionInfoDescription=OSM2Leaf QY8 Map Builder Setup
VersionInfoProductName=OSM2Leaf QY8 Map Builder
VersionInfoTextVersion={#AppVersion}
VersionInfoCopyright=GPL-3.0-or-later / ODbL-1.0

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "portuguese"; MessagesFile: "compiler:Languages\Portuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#StageDir}\OSM2LeafMapBuilder.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#StageDir}\qy8-extras.exe"; DestDir: "{app}"; Flags: ignoreversion skipifsourcedoesntexist
Source: "{#StageDir}\python\*"; DestDir: "{app}\python"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\osm2clarion\*"; DestDir: "{app}\osm2clarion"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\OSM2Leaf QY8 Map Builder"; Filename: "{app}\OSM2LeafMapBuilder.exe"; IconFilename: "{app}\OSM2LeafMapBuilder.exe"; IconIndex: 0
Name: "{autodesktop}\OSM2Leaf QY8 Map Builder"; Filename: "{app}\OSM2LeafMapBuilder.exe"; IconFilename: "{app}\OSM2LeafMapBuilder.exe"; IconIndex: 0; Tasks: desktopicon

[Run]
Filename: "{app}\OSM2LeafMapBuilder.exe"; Description: "{cm:LaunchProgram,OSM2Leaf QY8 Map Builder}"; Flags: nowait postinstall skipifsilent
