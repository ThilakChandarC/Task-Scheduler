<#
  Registers a Windows Task Scheduler task that runs the booker every day at
  00:00:01 local time (Windows' equivalent of the systemd timer).

  * The trigger uses local wall-clock time without a UTC offset, so it keeps
    firing at 00:00:01 through CET/CEST changes. Windows' time zone must be
    "W. Europe Standard Time" (Berlin) - the script warns otherwise.
  * Runs pythonw.exe (no console window). Results: data\results.jsonl,
    logs: data\logs\booker.log.

  Usage (from D:\script):
      powershell -ExecutionPolicy Bypass -File deploy\windows\install_task.ps1
      ... -Prewarm            start at 23:59:30 and book at exactly 00:00:01
      ... -RunWhenLoggedOff   run even when nobody is logged on (needs an
                              elevated/administrator PowerShell)
#>
param(
    [string]$InstallDir = (Resolve-Path "$PSScriptRoot\..\..").Path,
    [string]$TaskName = "GymBooker",
    [switch]$Prewarm,
    [switch]$RunWhenLoggedOff
)
$ErrorActionPreference = "Stop"

$tz = (Get-TimeZone).Id
if ($tz -ne "W. Europe Standard Time") {
    Write-Warning "Windows time zone is '$tz', not 'W. Europe Standard Time' (Berlin). The task fires at LOCAL 00:00:01; the script itself always computes dates in Europe/Berlin."
}

$pythonw = Join-Path $InstallDir ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pythonw)) { throw "Virtualenv not found - run deploy\windows\setup.ps1 first." }

$cmdArgs = "`"$InstallDir\booker.py`" --config `"$InstallDir\config.toml`" run"
$time = "00:00:01"
if ($Prewarm) { $cmdArgs += " --prewarm"; $time = "23:59:30" }

$action = New-ScheduledTaskAction -Execute $pythonw -Argument $cmdArgs -WorkingDirectory $InstallDir
$start = (Get-Date).Date.Add([TimeSpan]::Parse($time))
$trigger = New-ScheduledTaskTrigger -Daily -At $start
# Local time WITHOUT offset => follows daylight-saving changes.
$trigger.StartBoundary = $start.ToString("yyyy-MM-dd'T'HH:mm:ss")

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable -WakeToRun `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10)

$user = "$env:USERDOMAIN\$env:USERNAME"
if ($RunWhenLoggedOff) {
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType S4U -RunLevel Limited
} else {
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
}

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal -Force `
    -Description "Books the gym slot for today+2 (19:00, fallback 20:30)." | Out-Null

$info = Get-ScheduledTask -TaskName $TaskName | Get-ScheduledTaskInfo
Write-Host "Task '$TaskName' registered. Next run: $($info.NextRunTime)"
Write-Host "Make sure the PC is on (or sleeping with wake timers enabled) at midnight."
