; The Windows installer: puts the PyApp executable in the user's
; %LOCALAPPDATA%\Programs\pimpmyrice as pimp.exe and adds that folder to the
; user Path. pyapp.yaml builds it with
;   ISCC.exe /DAppVersion=<version> /DExeSource=<pyapp exe> /O<out dir> inno_setup.iss
; agents_docs/release.md describes what install, upgrade and uninstall do.

#ifndef AppVersion
  #error Pass /DAppVersion=<version>
#endif
#ifndef ExeSource
  #error Pass /DExeSource=<path to the PyApp executable>
#endif

[Setup]
; Never change AppId: an upgrade finds the installed version through it.
AppId={{DE58BF12-FE33-4818-B966-3C80F738D829}
AppName=pimpmyrice
AppVersion={#AppVersion}
AppPublisherURL=https://github.com/daddodev/pimpmyrice
; Per user, without admin: {autopf} is %LOCALAPPDATA%\Programs here.
PrivilegesRequired=lowest
DefaultDirName={autopf}\pimpmyrice
DisableProgramGroupPage=yes
; Setup tells running programs that the environment changed, so new terminals
; see the Path entry. The uninstaller does the same.
ChangesEnvironment=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputBaseFilename=pimpmyrice-{#AppVersion}-windows-x86_64-setup
UninstallDisplayIcon={app}\pimp.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Tasks]
; Only on a fresh install. An upgrade keeps whether the daemon starts at login,
; which the user may have changed since with pimp or in Task Manager.
Name: daemon; Description: "Start the pimp daemon at login (runs pimp daemon enable)"; Check: IsFreshInstall

[Files]
Source: "{#ExeSource}"; DestDir: "{app}"; DestName: "pimp.exe"; Flags: ignoreversion

[Code]
const
  EnvironmentKey = 'Environment';
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';
  // the value `pimp daemon enable` writes, outside PIMP_TESTING
  RunValue = 'PimpMyRice';
  // where Windows records that the user turned a Run entry off
  StartupApprovedKey = 'Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run';
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{DE58BF12-FE33-4818-B966-3C80F738D829}_is1';

var
  Upgrading: Boolean;
  WasEnabled: Boolean;

function InitializeSetup: Boolean;
begin
  Upgrading := RegKeyExists(HKCU, UninstallKey);
  Result := True;
end;

function IsFreshInstall: Boolean;
begin
  Result := not Upgrading;
end;

{ Task Manager and Settings write a binary value whose first byte is odd when
  the user turned the entry off. }
function StartupTurnedOff: Boolean;
var
  Data: AnsiString;
begin
  Result := RegQueryBinaryValue(HKCU, StartupApprovedKey, RunValue, Data) and
    (Length(Data) > 0) and (Ord(Data[1]) and 1 = 1);
end;

function RunPimp(const Exe, Params: String): Integer;
var
  Code: Integer;
begin
  if not Exec(Exe, Params, '', SW_HIDE, ewWaitUntilTerminated, Code) then
    Code := -1;
  Log(Format('"%s" %s exited with %d', [Exe, Params, Code]));
  Result := Code;
end;

{ Whether a program runs from the runtime. Windows lets a running program's
  folder be renamed, but refuses write access to an .exe or .dll that a
  process has loaded. Every Python process loads python.exe or pythonw.exe
  and python3XX.dll from <runtime>\python. }
function RuntimeInUse(const Dir: String): Boolean;
var
  FindRec: TFindRec;
  Name, Ext: String;
  Stream: TFileStream;
begin
  Result := False;
  if not FindFirst(Dir + '\python\*', FindRec) then
    Exit;
  try
    repeat
      Name := Dir + '\python\' + FindRec.Name;
      Ext := Lowercase(ExtractFileExt(FindRec.Name));
      if (FindRec.Attributes and FILE_ATTRIBUTE_DIRECTORY = 0) and
         ((Ext = '.exe') or (Ext = '.dll')) then
      begin
        try
          { a loaded image refuses write access whatever the share mode;
            denying no sharing keeps a virus scan's read from looking like
            a running program }
          Stream := TFileStream.Create(Name, fmOpenReadWrite or fmShareDenyNone);
          Stream.Free;
        except
          Log('In use: ' + Name);
          Result := True;
        end;
      end;
    until Result or not FindNext(FindRec);
  finally
    FindClose(FindRec);
  end;
end;

{ PyApp unpacks Python into %LOCALAPPDATA%\pyapp\data\pimpmyrice\<distribution
  id>\<version> on the first run, and keeps a copy of the embedded archive in
  %LOCALAPPDATA%\pyapp\cache\distributions\<distribution id>. Only the
  executable knows its distribution id, so it names the folder (`self
  python-path`) and removes the archive (`self cache dist --remove`).
  PyApp's `self remove` would delete files until it reached one in use and
  leave a broken runtime that PyApp still takes as unpacked, so this checks
  first that nothing runs from it. It then moves the folder aside before
  deleting it, so a delete that stops halfway leaves no runtime that PyApp
  would run.
  Returns False when a program still runs from the runtime, which stays. The
  daemon must be stopped first. }
function RemoveUnpacked(const Exe: String): Boolean;
var
  Output: TExecOutput;
  Code, Attempt: Integer;
  Dir, Doomed: String;
  InUse: Boolean;
begin
  Result := True;
  if not ExecAndCaptureOutput(Exe, 'self python-path', '', SW_SHOWNORMAL,
      ewWaitUntilTerminated, Code, Output) or (Code <> 0) or Output.Error or
     (GetArrayLength(Output.StdOut) = 0) then
  begin
    Log('Could not ask ' + Exe + ' where its Python is; leaving it');
    Exit;
  end;
  { <install dir>\python\python.exe, by PYAPP_DISTRIBUTION_PYTHON_PATH in
    pyapp.yaml }
  Dir := ExtractFileDir(ExtractFileDir(Trim(Output.StdOut[0])));
  Log('The runtime is ' + Dir);
  if DirExists(Dir) then
  begin
    for Attempt := 1 to 5 do
    begin
      InUse := RuntimeInUse(Dir);
      if not InUse then
        Break;
      { a stopped process can hold its files for a moment }
      Sleep(1000);
    end;
    if InUse then
    begin
      Log('A program still runs from ' + Dir);
      Result := False;
      Exit;
    end;
    Doomed := Dir + '.removing';
    if DirExists(Doomed) then
      DelTree(Doomed, True, True, True);
    { what an earlier removal could not delete stays; take another name }
    if DirExists(Doomed) then
      Doomed := Dir + '.removing-' + GetDateTimeString('yyyymmddhhnnss', #0, #0);
    if not RenameFile(Dir, Doomed) then
    begin
      Log('Could not move ' + Dir + ' aside');
      Result := False;
      Exit;
    end;
    if not DelTree(Doomed, True, True, True) then
      Log('Could not delete all of ' + Doomed);
  end;
  RunPimp(Exe, 'self cache dist --remove');
end;

{ What RemoveUnpacked leaves: the empty folders above the version's, and
  the lock files. RemoveDir only removes empty folders, so other versions and
  other PyApp programs keep theirs. }
procedure RemoveEmptyPyAppFolders;
var
  PyApp, Data: String;
  FindRec: TFindRec;
begin
  PyApp := ExpandConstant('{localappdata}\pyapp');
  Data := PyApp + '\data\pimpmyrice';
  if FindFirst(Data + '\*', FindRec) then
  begin
    try
      repeat
        if (FindRec.Attributes and FILE_ATTRIBUTE_DIRECTORY <> 0) and
           (FindRec.Name <> '.') and (FindRec.Name <> '..') then
          RemoveDir(Data + '\' + FindRec.Name);
      until not FindNext(FindRec);
    finally
      FindClose(FindRec);
    end;
  end;
  RemoveDir(Data);
  RemoveDir(PyApp + '\data');
  DelTree(PyApp + '\cache\locks\installation-pimpmyrice-*', False, True, False);
  RemoveDir(PyApp + '\cache\locks');
  RemoveDir(PyApp + '\cache\distributions');
  RemoveDir(PyApp + '\cache');
  RemoveDir(PyApp);
end;

function SameDir(Entry, Dir: String): Boolean;
begin
  Result := CompareText(RemoveBackslashUnlessRoot(RemoveQuotes(Trim(Entry))),
    RemoveBackslashUnlessRoot(Dir)) = 0;
end;

{ Splits Path at ';' and drops the entries that name Dir. The other entries,
  empty ones included, keep their text and order. }
function WithoutDir(const Path, Dir: String; var Removed: Integer): String;
var
  Rest, Entry: String;
  Sep: Integer;
  First: Boolean;
begin
  Result := '';
  Removed := 0;
  First := True;
  Rest := Path;
  repeat
    Sep := Pos(';', Rest);
    if Sep = 0 then
      Entry := Rest
    else
    begin
      Entry := Copy(Rest, 1, Sep - 1);
      Delete(Rest, 1, Sep);
    end;
    if SameDir(Entry, Dir) then
      Removed := Removed + 1
    else
    begin
      if not First then
        Result := Result + ';';
      Result := Result + Entry;
      First := False;
    end;
  until Sep = 0;
end;

{ Writes the user Path itself, never with setx: RegQueryStringValue returns
  the raw text without expanding %VARIABLES%, and RegWriteStringValue keeps
  an existing REG_EXPAND_SZ value REG_EXPAND_SZ. }
procedure AddToPath;
var
  Path, Dir, Rest: String;
  Removed: Integer;
begin
  Dir := ExpandConstant('{app}');
  if not RegQueryStringValue(HKCU, EnvironmentKey, 'Path', Path) then
  begin
    Log('Creating the user Path');
    RegWriteExpandStringValue(HKCU, EnvironmentKey, 'Path', Dir);
    Exit;
  end;
  Rest := WithoutDir(Path, Dir, Removed);
  if Removed > 0 then
  begin
    Log('The user Path already has ' + Dir);
    Exit;
  end;
  { Always ';' + Dir, even after a trailing ';', so removing the entry gives
    back the old value exactly. }
  if Path = '' then
    Path := Dir
  else
    Path := Path + ';' + Dir;
  if not RegWriteStringValue(HKCU, EnvironmentKey, 'Path', Path) then
    RaiseException('Could not add ' + Dir + ' to the user Path');
  Log('Added ' + Dir + ' to the user Path');
end;

procedure RemoveFromPath;
var
  Path, Dir, Rest: String;
  Removed: Integer;
begin
  Dir := ExpandConstant('{app}');
  if not RegQueryStringValue(HKCU, EnvironmentKey, 'Path', Path) then
    Exit;
  Rest := WithoutDir(Path, Dir, Removed);
  if Removed = 0 then
    Exit;
  if Rest = '' then
    RegDeleteValue(HKCU, EnvironmentKey, 'Path')
  else
    RegWriteStringValue(HKCU, EnvironmentKey, 'Path', Rest);
  Log('Removed ' + Dir + ' from the user Path');
end;

{ An upgrade: the previous pimp.exe stops the daemon, which runs from its
  unpacked Python, and removes that Python. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  OldExe: String;
begin
  Result := '';
  WasEnabled := RegValueExists(HKCU, RunKey, RunValue);
  OldExe := ExpandConstant('{app}\pimp.exe');
  if FileExists(OldExe) then
  begin
    { `pimp daemon enable` would turn an entry the user turned off back on,
      and the value would name a removed Python, so remove it instead. }
    if WasEnabled and StartupTurnedOff then
    begin
      RunPimp(OldExe, 'daemon disable');
      WasEnabled := False;
    end;
    RunPimp(OldExe, 'daemon stop');
    { A pimp command still running keeps the previous runtime. Only disk is
      lost, so the upgrade goes on. }
    if not RemoveUnpacked(OldExe) then
      Log('Leaving the previous version''s Python: a pimp command runs from it');
    RemoveEmptyPyAppFolders;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Code: Integer;
begin
  if CurStep <> ssPostInstall then
    Exit;
  AddToPath;
  { The Run value names the unpacked pythonw.exe of one version, so an
    upgrade enables the daemon again when it was enabled. }
  if WizardIsTaskSelected('daemon') or WasEnabled then
  begin
    Code := RunPimp(ExpandConstant('{app}\pimp.exe'), 'daemon enable');
    if Code <> 0 then
      SuppressibleMsgBox(Format('pimp daemon enable failed with exit code %d. ' +
        'Run it in a terminal to see why.', [Code]), mbError, MB_OK, IDOK);
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Exe: String;
begin
  if CurUninstallStep = usUninstall then
  begin
    Exe := ExpandConstant('{app}\pimp.exe');
    if FileExists(Exe) then
    begin
      { removes the Run value and its Startup setting, and stops the daemon }
      RunPimp(Exe, 'daemon disable');
      { Nothing would remove the runtime once pimp.exe is gone, so stop
        before any file goes. Abort here leaves the install as it was, and
        the uninstaller exits non-zero. }
      if not RemoveUnpacked(Exe) then
      begin
        SuppressibleMsgBox('A pimp command is still running, or pimp''s ' +
          'Python could not be removed. Close every pimp command and ' +
          'uninstall pimpmyrice again. pimp daemon disable has already run.',
          mbError, MB_OK, IDOK);
        Abort;
      end;
    end;
    RemoveFromPath;
  end
  else if CurUninstallStep = usPostUninstall then
    RemoveEmptyPyAppFolders;
end;
