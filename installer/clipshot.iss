; ClipShot's Windows installer, for Inno Setup 7 (https://jrsoftware.org/isinfo.php).
; Build it with "build.bat installer", which first builds dist\ClipShot.exe and the licences
; next to it, then compiles this script into dist\ClipShot-Setup.exe.
;
; It installs for the current user only, into %LOCALAPPDATA%\Programs\ClipShot, without admin
; rights. That folder is the user's own, so ClipShot's updater (clipshot/updates.py) can replace
; ClipShot.exe there without asking for admin rights.
;
; Settings (HKCU\Software\ClipShot), captures and edits are never touched, neither by an
; upgrade nor by the uninstaller.

; The version comes from clipshot/__init__.py; ISCC /DAppVersion=x.y.z overrides it.
#ifndef AppVersion
  #define VersionFile FileOpen(AddBackslash(SourcePath) + "..\clipshot\__init__.py")
  #define AppVersion ""
  #sub ReadVersionLine
    #define VersionLine FileRead(VersionFile)
    #if Pos("__version__", VersionLine) == 1
      #expr AppVersion = Copy(VersionLine, Pos('"', VersionLine) + 1, RPos('"', VersionLine) - Pos('"', VersionLine) - 1)
    #endif
  #endsub
  #for {0; !FileEof(VersionFile) && AppVersion == ""; 0} ReadVersionLine
  #expr FileClose(VersionFile)
  #if AppVersion == ""
    #error __version__ not found in clipshot\__init__.py
  #endif
#endif

; How a running ClipShot is found and asked to quit (see clipshot/app.py and platform_win.py).
; Tests override them so that they never close the ClipShot the user is running.
#ifndef PipePrefix
  #define PipePrefix "clipshot-"
#endif
#ifndef RunningMutex
  #define RunningMutex "ClipShotRunning"
#endif

[Setup]
; never change the AppId: upgrades and the uninstaller find an installed ClipShot by it
AppId={{F99DE89B-EF00-4D25-80A8-6397E9861A94}
AppName=ClipShot
AppVersion={#AppVersion}
AppVerName=ClipShot {#AppVersion}
AppPublisher=Tob1WanKen0bi
AppPublisherURL=https://github.com/Tob1WanKen0bi/ClipShot
AppSupportURL=https://github.com/Tob1WanKen0bi/ClipShot/issues
AppUpdatesURL=https://github.com/Tob1WanKen0bi/ClipShot/releases
AppCopyright=ClipShot is free software under the GNU GPL, version 3
VersionInfoDescription=ClipShot Setup
VersionInfoProductName=ClipShot
VersionInfoProductTextVersion={#AppVersion}
PrivilegesRequired=lowest
; {autopf} is %LOCALAPPDATA%\Programs for a per-user install
DefaultDirName={autopf}\ClipShot
DisableProgramGroupPage=yes
UsePreviousTasks=no
SetupArchitecture=x64
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
WizardStyle=modern dynamic
SetupIconFile=..\assets\clipshot.ico
UninstallDisplayIcon={app}\ClipShot.exe
UninstallDisplayName=ClipShot
InfoBeforeFile=..\LICENSE
OutputDir=..\dist
OutputBaseFilename=ClipShot-Setup
Compression=lzma2/max
SolidCompression=yes
; a ClipShot the code below couldn't close still holds ClipShot.exe: Windows' Restart Manager
; then offers to close it
CloseApplications=yes
RestartApplications=no

[Messages]
WizardInfoBefore=License
InfoBeforeLabel=ClipShot is free software under the GNU General Public License, version 3.
InfoBeforeClickLabel=You don't need to accept it to use ClipShot. It lets you share and change ClipShot, as long as you pass on the same freedom. A copy is installed with ClipShot. Click Next to continue.
ConfirmUninstall=Remove %1 from this PC?%n%nYour captures, your edits to them and your settings are kept. The captures stay in their folder (Pictures\ClipShot unless you chose another one), and your edits and settings are used again if you install ClipShot later.
UninstalledAll=%1 was removed from this PC.%n%nYour captures, your edits to them and your settings were kept.

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked
Name: "autostart"; Description: "&Start ClipShot when I sign in"; GroupDescription: "Starting:"; Flags: unchecked

[InstallDelete]
; whatever an earlier version installed: only this version's licences stay
Type: filesandordirs; Name: "{app}\licenses"
; left behind by the updater
Type: files; Name: "{app}\ClipShot.exe.old"
Type: files; Name: "{app}\ClipShot.exe.download"

[Files]
Source: "..\dist\ClipShot.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\LICENSE.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\licenses\*"; DestDir: "{app}\licenses"; Flags: ignoreversion

[Icons]
; the AppUserModelID matches what ClipShot sets for itself, so its windows, taskbar button and
; notifications belong to this shortcut
Name: "{autoprograms}\ClipShot"; Filename: "{app}\ClipShot.exe"; AppUserModelID: "ClipShot.ClipShot"; Comment: "Screenshots, scrolling captures and screen recordings"
Name: "{autodesktop}\ClipShot"; Filename: "{app}\ClipShot.exe"; AppUserModelID: "ClipShot.ClipShot"; Comment: "Screenshots, scrolling captures and screen recordings"; Tasks: desktopicon

[Run]
Filename: "{app}\ClipShot.exe"; Description: "Start ClipShot now"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: files; Name: "{app}\ClipShot.exe.old"
Type: files; Name: "{app}\ClipShot.exe.download"
Type: dirifempty; Name: "{app}"

[Code]
const
  // the same entry ClipShot writes itself: Settings.start_with_os in clipshot/settings.py
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';
  RunValue = 'ClipShot';
  GENERIC_WRITE = $40000000;
  OPEN_EXISTING = 3;
  ERROR_FILE_NOT_FOUND = 2;
  QuitWaitSeconds = 15;
  StillRunning = 'ClipShot is still running.' + #13#10#13#10 +
    'Quit it from its icon in the notification area of the taskbar (right-click it and choose ' +
    'Quit ClipShot), then click Retry.';

var
  TasksPreset: Boolean;
  OnlyThisCopy: Boolean;     // the uninstaller leaves a ClipShot running from elsewhere alone

function CreateFile(Name: String; Access, Share: Cardinal; Security: NativeInt;
  Disposition, Flags: Cardinal; Template: NativeInt): NativeInt;
  external 'CreateFileW@kernel32.dll stdcall';
function WriteFile(Handle: NativeInt; Buffer: AnsiString; Count: Cardinal;
  var Written: Cardinal; Overlapped: NativeInt): Boolean;
  external 'WriteFile@kernel32.dll stdcall';
function CloseHandle(Handle: NativeInt): Boolean;
  external 'CloseHandle@kernel32.dll stdcall';
function WaitNamedPipe(Name: String; Timeout: Cardinal): Boolean;
  external 'WaitNamedPipeW@kernel32.dll stdcall';

function ExePath: String;
begin
  Result := ExpandConstant('{app}\ClipShot.exe');
end;

function RunCommand: String;
begin
  // what _launch_command() in clipshot/settings.py gives for the installed exe
  Result := '"' + ExePath + '" --background';
end;

// --- a running ClipShot --------------------------------------------------

function PipeName: String;
var
  User: String;
begin
  // clipshot/app.py names its pipe after getpass.getuser(), which reads these in this order
  User := GetEnv('LOGNAME');
  if User = '' then User := GetEnv('USER');
  if User = '' then User := GetEnv('LNAME');
  if User = '' then User := GetEnv('USERNAME');
  Result := '\\.\pipe\{#PipePrefix}' + User;
end;

function PipeExists: Boolean;
begin
  // true also when the pipe is there but busy
  Result := WaitNamedPipe(PipeName, 1) or (DLLGetLastError <> ERROR_FILE_NOT_FOUND);
end;

// 1 if a program runs from Exe, 0 if not, -1 if Windows couldn't tell
function ExeRunning(Exe: String): Integer;
var
  Locator, Service, Found: Variant;
begin
  Result := -1;
  StringChangeEx(Exe, '\', '\\', True);
  StringChangeEx(Exe, '''', '\''', True);
  try
    Locator := CreateOleObject('WbemScripting.SWbemLocator');
    Service := Locator.ConnectServer('.', 'root\CIMV2');
    Found := Service.ExecQuery('SELECT ProcessId FROM Win32_Process WHERE ExecutablePath = ''' + Exe + '''');
    if Found.Count > 0 then Result := 1 else Result := 0;
  except
    Log('Could not ask WMI for running programs: ' + GetExceptionMessage);
  end;
end;

function ClipShotRunning: Boolean;
var
  Installed: Integer;
begin
  // the exe check also finds a ClipShot from before it marked itself as running
  Installed := ExeRunning(ExePath);
  if OnlyThisCopy and (Installed >= 0) then
    Result := Installed = 1
  else
    Result := (Installed = 1) or CheckForMutexes('{#RunningMutex}') or PipeExists;
end;

procedure AskToQuit;
var
  Pipe: NativeInt;
  Written: Cardinal;
begin
  // the command a second start sends the running one (see handle_command in clipshot/app.py)
  Pipe := CreateFile(PipeName, GENERIC_WRITE, 0, 0, OPEN_EXISTING, 0, 0);
  if Pipe = -1 then begin
    Log('No ClipShot to ask to quit at ' + PipeName);
    exit;
  end;
  if WriteFile(Pipe, 'quit', 4, Written, 0) then
    Log('Asked ClipShot to quit')
  else
    Log('Could not ask ClipShot to quit');
  CloseHandle(Pipe);
end;

function QuitAndWait: Boolean;
var
  I: Integer;
begin
  Result := not ClipShotRunning;
  if Result then exit;
  AskToQuit;
  // it may first ask what to do with an unsaved capture
  for I := 1 to QuitWaitSeconds * 4 do begin
    Sleep(250);
    if not ClipShotRunning then begin
      Sleep(500);     // the one-file exe removes its unpacked files after the app has quit
      Result := True;
      exit;
    end;
  end;
end;

function CloseClipShot: Boolean;
begin
  Result := QuitAndWait;
  while not Result do begin
    if SuppressibleMsgBox(StillRunning, mbError, MB_RETRYCANCEL, IDCANCEL) <> IDRETRY then
      exit;
    Result := QuitAndWait;
  end;
end;

// --- Setup ---------------------------------------------------------------

procedure CurPageChanged(CurPageID: Integer);
begin
  // the boxes start out as things are now: an upgrade changes nothing unless asked to
  if (CurPageID = wpSelectTasks) and not TasksPreset then begin
    TasksPreset := True;
    if RegValueExists(HKCU, RunKey, RunValue) then
      WizardSelectTasks('autostart');
    if FileExists(ExpandConstant('{autodesktop}\ClipShot.lnk')) then
      WizardSelectTasks('desktopicon');
  end;
end;

function UpdateReadyMemo(Space, NewLine, MemoUserInfoInfo, MemoDirInfo, MemoTypeInfo,
  MemoComponentsInfo, MemoGroupInfo, MemoTasksInfo: String): String;
begin
  Result := MemoDirInfo;
  if MemoTasksInfo <> '' then
    Result := Result + NewLine + NewLine + MemoTasksInfo;
  if ClipShotRunning then
    Result := Result + NewLine + NewLine + 'ClipShot is running. Setup will close it first.';
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not CloseClipShot then
    Result := 'ClipShot is still running. Quit it from its icon in the notification area of ' +
      'the taskbar (right-click it and choose Quit ClipShot), then run Setup again.';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep <> ssPostInstall then exit;
  if WizardIsTaskSelected('autostart') then
    RegWriteStringValue(HKCU, RunKey, RunValue, RunCommand)
  else if RegValueExists(HKCU, RunKey, RunValue) then begin
    if WizardSilent then
      // keeps starting at sign-in, from here rather than from an older copy elsewhere
      RegWriteStringValue(HKCU, RunKey, RunValue, RunCommand)
    else
      RegDeleteValue(HKCU, RunKey, RunValue);     // the box was ticked and the user unticked it
  end;
  if not WizardSilent and not WizardIsTaskSelected('desktopicon') then
    DeleteFile(ExpandConstant('{autodesktop}\ClipShot.lnk'));
end;

// --- Uninstall -----------------------------------------------------------

function InitializeUninstall: Boolean;
begin
  Result := True;
  // only one ClipShot runs at a time, so if it is this copy, it is the one that gets asked
  OnlyThisCopy := True;
  if not ClipShotRunning then exit;
  if SuppressibleMsgBox('ClipShot is running. Close it and continue?', mbConfirmation,
      MB_YESNO, IDYES) <> IDYES then begin
    Result := False;
    exit;
  end;
  Result := CloseClipShot;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Command: String;
begin
  if CurUninstallStep <> usUninstall then exit;
  // only an entry for this copy: another copy elsewhere may still be used
  if RegQueryStringValue(HKCU, RunKey, RunValue, Command) and
      (Pos(Lowercase(ExePath), Lowercase(Command)) > 0) then
    RegDeleteValue(HKCU, RunKey, RunValue);
end;
