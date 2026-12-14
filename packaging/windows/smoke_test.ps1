# Checks the Windows installer on a CI runner: silent installs with and
# without the daemon task, `pimp info` from a shell that reads Path from the
# registry, upgrades that keep whether the daemon starts at login, an uninstall
# that stops while a pimp command runs, and silent uninstalls that leave no
# Path entry, no Run value and no unpacked Python.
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
$approvedKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run'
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

function Get-PimpValue([string]$key) {
    $item = Get-ItemProperty -Path $key -ErrorAction SilentlyContinue
    if ($null -eq $item -or -not ($item.PSObject.Properties.Name -contains 'PimpMyRice')) { return $null }
    return $item.PimpMyRice
}

function Get-RunValue { return Get-PimpValue $runKey }

# What Task Manager writes when the user turns the entry off
function Set-StartupOff {
    if (-not (Test-Path $approvedKey)) { New-Item -Path $approvedKey -Force | Out-Null }
    Set-ItemProperty -Path $approvedKey -Name PimpMyRice -Type Binary -Value ([byte[]](3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0))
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

function Invoke-Uninstaller([switch]$ExpectFailure) {
    $script:step++
    $log = Join-Path $logs "uninstall-$script:step.log"
    $uninstaller = Join-Path $app 'unins000.exe'
    Write-Host "== $uninstaller"
    $process = Start-Process -FilePath $uninstaller -ArgumentList @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/LOG=$log") -PassThru
    $process.WaitForExit()
    if ($ExpectFailure) {
        if ($process.ExitCode -eq 0) { Fail 'the uninstaller exited with 0 while pimp ran' }
        Write-Host "The uninstaller exited with $($process.ExitCode)"
        # the abort's own reason, not some other failure
        if (-not (Select-String -Path $log -SimpleMatch 'A program still runs from' -Quiet)) {
            Get-Content $log
            Fail 'the uninstall log does not say that a program still runs from the runtime'
        }
        return
    }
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

function Assert-Uninstalled {
    $path = Get-UserPath
    if ($null -eq $path) { Fail 'the uninstall deleted the user Path' }
    if ($path.Kind -ne 'ExpandString') { Fail "the user Path is $($path.Kind) after the uninstall" }
    if ($path.Value -cne $seed) { Fail "the user Path is '$($path.Value)' after the uninstall, expected '$seed'" }
    if ($null -ne (Get-RunValue)) { Fail 'the Run value is still there after the uninstall' }
    if ($null -ne (Get-PimpValue $approvedKey)) { Fail 'the StartupApproved value is still there after the uninstall' }
    if (Test-Path $pyapp) {
        Get-ChildItem $pyapp -Recurse | ForEach-Object { Write-Host $_.FullName }
        Fail "$pyapp is still there after the uninstall"
    }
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

    # 1. A fresh install without the daemon task.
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

    # 2. An upgrade: the previous pimp.exe removes its Python. The task shows
    # only on a fresh install, so /TASKS=daemon changes nothing here.
    Invoke-Installer @('/TASKS=daemon')
    Assert-PathOnce $withApp
    if (Test-Path $unpacked) { Fail "$unpacked is still there after the upgrade" }
    if (Test-Path (Join-Path $pyapp 'cache\distributions')) { Fail 'the cached archive is still there after the upgrade' }
    if ($null -ne (Get-RunValue)) { Fail 'the upgrade enabled the daemon' }

    # 3. Uninstall.
    Invoke-Uninstaller
    Assert-Uninstalled

    # 4. A fresh install with the daemon task.
    Invoke-Installer @('/TASKS=daemon')
    Assert-PathOnce $withApp
    Assert-Enabled
    $firstPid = (Get-DaemonStatus).pid

    # 5. An upgrade keeps it enabled: the daemon stops, its Python goes, and
    # `pimp daemon enable` unpacks the new one and starts it.
    Invoke-Installer @()
    Assert-PathOnce $withApp
    Assert-Enabled
    $secondPid = (Get-DaemonStatus).pid
    if ($secondPid -eq $firstPid) { Fail 'the daemon kept running through the upgrade' }

    # 6. The user turned the entry off in Task Manager: an upgrade must not turn
    # it on again, so it removes the entry.
    Set-StartupOff
    if ((Get-DaemonStatus).login) { Fail 'pimp daemon status reports login: true for an entry turned off' }
    Invoke-Installer @()
    Assert-PathOnce $withApp
    if ($null -ne (Get-RunValue)) { Fail 'the upgrade kept the Run value of an entry turned off' }
    if ($null -ne (Get-PimpValue $approvedKey)) { Fail 'the upgrade left the StartupApproved value' }
    if ($null -ne (Get-Process -Id $secondPid -ErrorAction SilentlyContinue)) { Fail 'the daemon still runs after the upgrade' }

    # 7. Enabled again with pimp and turned off again in Task Manager, then
    # uninstalled.
    & $exe daemon enable
    if ($LASTEXITCODE -ne 0) { Fail "pimp daemon enable exited with $LASTEXITCODE" }
    Assert-Enabled
    Set-StartupOff
    $daemonPid = (Get-DaemonStatus).pid

    # 8. A pimp command runs from the runtime, here a test daemon in the
    # foreground, so the uninstall must stop before it removes anything.
    $busy = Join-Path $env:RUNNER_TEMP 'busy'
    New-Item -ItemType Directory -Force $busy | Out-Null
    $env:PIMP_TESTING = '1'
    try {
        $command = Start-Process -FilePath $exe -ArgumentList @('daemon', 'start', '--port', '5872', '--no-tray') -WorkingDirectory $busy -PassThru -NoNewWindow
        Push-Location $busy
        try {
            $deadline = (Get-Date).AddMinutes(2)
            while (-not (Get-DaemonStatus).running) {
                if ($command.HasExited) { Fail "the foreground pimp exited with $($command.ExitCode)" }
                if ((Get-Date) -gt $deadline) { Fail 'the foreground pimp did not start' }
                Start-Sleep -Seconds 1
            }
        } finally {
            Pop-Location
        }
    } finally {
        Remove-Item Env:PIMP_TESTING
    }
    $runtime = @(Get-UnpackedPythons)
    if ($runtime.Count -ne 1) { Fail "expected one unpacked python.exe, found $($runtime.Count)" }
    Invoke-Uninstaller -ExpectFailure
    if (-not (Test-Path $exe)) { Fail "the failed uninstall removed $exe" }
    if (-not (Test-Path $uninstallKey)) { Fail 'the failed uninstall removed its uninstall key' }
    Assert-PathOnce $withApp
    if (-not (Test-Path $runtime[0].FullName)) { Fail 'the failed uninstall removed the runtime' }
    Invoke-NewShell "`$env:PIMP_TESTING = '1'; pimp info; exit `$LASTEXITCODE"

    # 9. With the command stopped, the uninstall goes through.
    Push-Location $busy
    try {
        $env:PIMP_TESTING = '1'
        & $exe daemon stop
        if ($LASTEXITCODE -ne 0) { Fail "pimp daemon stop exited with $LASTEXITCODE" }
    } finally {
        Remove-Item Env:PIMP_TESTING
        Pop-Location
    }
    if (-not $command.WaitForExit(60000)) { Fail 'the foreground pimp did not exit' }
    Invoke-Uninstaller
    Assert-Uninstalled
    if ($null -ne (Get-Process -Id $daemonPid -ErrorAction SilentlyContinue)) { Fail 'the daemon still runs after the uninstall' }
    Write-Host 'The installer smoke test passed'
} finally {
    if ($null -eq $originalPath) {
        Remove-ItemProperty -Path $envKey -Name Path -ErrorAction SilentlyContinue
    } else {
        Set-ItemProperty -Path $envKey -Name Path -Value $originalPath.Value -Type $originalPath.Kind
    }
}
