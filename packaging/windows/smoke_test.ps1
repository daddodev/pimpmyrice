# Checks the Windows installer on a CI runner: a silent install, `pimp info`
# from a shell that reads Path from the registry, upgrades with and without the
# daemon task, and a silent uninstall that leaves no Path entry, no Run value
# and no unpacked Python.
# The installer's daemon task runs a real `pimp daemon enable`, which writes
# the user's Run value and starts a daemon on the default port. Run this only
# on a throwaway machine, such as a CI runner.
# Usage: smoke_test.ps1 <setup.exe>
param([Parameter(Mandatory)] [string]$Setup)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$Setup = (Resolve-Path $Setup).Path
$app = Join-Path $env:LOCALAPPDATA 'Programs\pimpmyrice'
$exe = Join-Path $app 'pimp.exe'
$pyapp = Join-Path $env:LOCALAPPDATA 'pyapp'
$unpacked = Join-Path $pyapp 'data\pimpmyrice'
$envKey = 'HKCU:\Environment'
$runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$uninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{DE58BF12-FE33-4818-B966-3C80F738D829}_is1'
$logs = Join-Path $env:RUNNER_TEMP 'installer-logs'
New-Item -ItemType Directory -Force $logs | Out-Null
$step = 0

function Fail([string]$message) { throw "check failed: $message" }

function Get-UserPath {
    $key = Get-Item $envKey
    $value = $key.GetValue('Path', $null, 'DoNotExpandEnvironmentNames')
    if ($null -eq $value) { return $null }
    return [pscustomobject]@{ Value = $value; Kind = $key.GetValueKind('Path') }
}

function Set-UserPath([string]$value) {
    Set-ItemProperty -Path $envKey -Name Path -Value $value -Type ExpandString
}

function Get-RunValue {
    $item = Get-ItemProperty -Path $runKey -ErrorAction SilentlyContinue
    if ($null -eq $item -or -not ($item.PSObject.Properties.Name -contains 'PimpMyRice')) { return $null }
    return $item.PimpMyRice
}

function Invoke-Installer([string[]]$arguments) {
    $script:step++
    $log = Join-Path $logs "setup-$script:step.log"
    $all = @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/LOG=$log") + $arguments
    Write-Host "== setup $all"
    # WaitForExit waits for Setup alone, not for the daemon it may start
    $process = Start-Process -FilePath $Setup -ArgumentList $all -PassThru
    $process.WaitForExit()
    if ($process.ExitCode -ne 0) { Fail "setup exited with $($process.ExitCode)" }
}

function Invoke-Uninstaller {
    $log = Join-Path $logs 'uninstall.log'
    $uninstaller = Join-Path $app 'unins000.exe'
    Write-Host "== $uninstaller"
    $process = Start-Process -FilePath $uninstaller -ArgumentList @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/LOG=$log") -PassThru
    $process.WaitForExit()
    if ($process.ExitCode -ne 0) { Fail "the uninstaller exited with $($process.ExitCode)" }
    # The uninstaller runs a copy of itself from %TEMP%; wait for that copy too.
    $deadline = (Get-Date).AddMinutes(3)
    while ((Test-Path $uninstallKey) -or (Test-Path $app)) {
        if ((Get-Date) -gt $deadline) { Fail 'the uninstall did not finish within 3 minutes' }
        Start-Sleep -Seconds 1
    }
}

# A new shell, as a new terminal would start: PATH comes from the registry.
function Invoke-NewShell([string]$command) {
    $work = Join-Path $env:RUNNER_TEMP "shell-$script:step"
    New-Item -ItemType Directory -Force $work | Out-Null
    $prelude = '$env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User"); '
    Push-Location $work
    try {
        & pwsh -NoProfile -NonInteractive -Command ($prelude + $command)
        if ($LASTEXITCODE -ne 0) { Fail "the new shell exited with $LASTEXITCODE running: $command" }
    } finally {
        Pop-Location
    }
}

function Assert-PathOnce([string]$expected) {
    $path = Get-UserPath
    if ($null -eq $path) { Fail 'the user Path is gone' }
    if ($path.Kind -ne 'ExpandString') { Fail "the user Path is $($path.Kind), expected ExpandString" }
    if ($path.Value -cne $expected) { Fail "the user Path is '$($path.Value)', expected '$expected'" }
    $count = @($path.Value.Split(';') | Where-Object { $_.TrimEnd('\') -ieq $app }).Count
    if ($count -ne 1) { Fail "the user Path has $count entries for $app" }
}

function Get-UnpackedPythons {
    if (-not (Test-Path $unpacked)) { return @() }
    # <distribution id>\<version>\python\python.exe; Lib\venv holds other copies
    return @(Get-ChildItem (Join-Path $unpacked '*\*\python\python.exe') -ErrorAction SilentlyContinue)
}

function Get-DaemonStatus {
    $json = & $exe daemon status --json
    if ($LASTEXITCODE -ne 0) { Fail "pimp daemon status exited with $LASTEXITCODE" }
    return ($json | Out-String | ConvertFrom-Json)
}

function Assert-Enabled {
    $value = Get-RunValue
    if ($null -eq $value) { Fail 'the Run value PimpMyRice is missing' }
    Write-Host "Run value: $value"
    if ($value -notmatch '^"(?<pythonw>[^"]+\\pythonw\.exe)" -P -m pimpmyrice daemon start --detach$') {
        Fail "unexpected Run value: $value"
    }
    $pythonw = $Matches.pythonw
    if (-not (Test-Path $pythonw)) { Fail "the Run value names $pythonw, which does not exist" }
    if (-not $pythonw.StartsWith($unpacked + '\', [StringComparison]::OrdinalIgnoreCase)) {
        Fail "the Run value names $pythonw, outside $unpacked"
    }
    $status = Get-DaemonStatus
    if (-not $status.running) { Fail 'the daemon does not run' }
    if (-not $status.login) { Fail 'pimp daemon status reports login: false' }
}

$originalPath = Get-UserPath
try {
    if ($null -ne (Get-Command pimp -ErrorAction SilentlyContinue)) { Fail 'pimp is on PATH before the install' }
    if ($null -ne (Get-RunValue)) { Fail 'the Run value exists before the install' }
    if (Test-Path $unpacked) { Fail "$unpacked exists before the install" }

    # A REG_EXPAND_SZ Path with an unexpanded variable, which must stay as is.
    $seed = '%USERPROFILE%\pimp-seed'
    if ($null -ne $originalPath -and $originalPath.Value -ne '') { $seed = "$($originalPath.Value);$seed" }
    Set-UserPath $seed
    $withApp = "$seed;$app"

    # 1. Install without the daemon task.
    Invoke-Installer @('/MERGETASKS=!daemon')
    if (-not (Test-Path $exe)) { Fail "$exe is missing" }
    Assert-PathOnce $withApp
    if ($null -ne (Get-RunValue)) { Fail 'the Run value exists without the daemon task' }
    Invoke-NewShell "`$c = Get-Command pimp -ErrorAction Stop; if (`$c.Source -ne '$exe') { Write-Error `"pimp is `$(`$c.Source)`"; exit 3 }; `$env:PIMP_TESTING = '1'; pimp info; exit `$LASTEXITCODE"
    $pythons = @(Get-UnpackedPythons)
    if ($pythons.Count -ne 1) { Fail "expected one unpacked python.exe under $unpacked, found $($pythons.Count)" }
    Write-Host "PyApp unpacked Python into $($pythons[0].Directory.Parent.FullName)"
    $archives = @(Get-ChildItem (Join-Path $pyapp 'cache\distributions') -File)
    if ($archives.Count -ne 1) { Fail "expected one cached archive, found $($archives.Count)" }
    Write-Host "PyApp cached the archive as $($archives[0].FullName)"

    # 2. An upgrade without the task: the previous pimp.exe removes its Python.
    Invoke-Installer @('/MERGETASKS=!daemon')
    Assert-PathOnce $withApp
    if (Test-Path $unpacked) { Fail "$unpacked is still there after the upgrade" }
    if (Test-Path (Join-Path $pyapp 'cache\distributions')) { Fail 'the cached archive is still there after the upgrade' }
    if ($null -ne (Get-RunValue)) { Fail 'the Run value appeared' }

    # 3. An upgrade with the task enables the daemon.
    Invoke-Installer @('/TASKS=daemon')
    Assert-PathOnce $withApp
    Assert-Enabled
    $firstPid = (Get-DaemonStatus).pid

    # 4. An upgrade without the task keeps it enabled: the daemon stops, its
    # Python goes, and `pimp daemon enable` unpacks it again and starts it.
    Invoke-Installer @('/MERGETASKS=!daemon')
    Assert-PathOnce $withApp
    Assert-Enabled
    if ((Get-DaemonStatus).pid -eq $firstPid) { Fail 'the daemon kept running through the upgrade' }

    # 5. The uninstall leaves no trace.
    $daemonPid = (Get-DaemonStatus).pid
    Invoke-Uninstaller
    $path = Get-UserPath
    if ($null -eq $path) { Fail 'the uninstall deleted the user Path' }
    if ($path.Kind -ne 'ExpandString') { Fail "the user Path is $($path.Kind) after the uninstall" }
    if ($path.Value -cne $seed) { Fail "the user Path is '$($path.Value)' after the uninstall, expected '$seed'" }
    if ($null -ne (Get-RunValue)) { Fail 'the Run value is still there after the uninstall' }
    if ($null -ne (Get-Process -Id $daemonPid -ErrorAction SilentlyContinue)) { Fail 'the daemon still runs after the uninstall' }
    if (Test-Path $pyapp) {
        Get-ChildItem $pyapp -Recurse | ForEach-Object { Write-Host $_.FullName }
        Fail "$pyapp is still there after the uninstall"
    }
    Write-Host 'The installer smoke test passed'
} finally {
    if ($null -eq $originalPath) {
        Remove-ItemProperty -Path $envKey -Name Path -ErrorAction SilentlyContinue
    } else {
        Set-ItemProperty -Path $envKey -Name Path -Value $originalPath.Value -Type $originalPath.Kind
    }
}
