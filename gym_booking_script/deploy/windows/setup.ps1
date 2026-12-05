<#
  One-time setup on Windows: creates .venv, installs dependencies and
  Playwright's Chromium. Run from any folder:
      powershell -ExecutionPolicy Bypass -File D:\script\deploy\windows\setup.ps1
#>
param(
    [string]$InstallDir = (Resolve-Path "$PSScriptRoot\..\..").Path
)
$ErrorActionPreference = "Stop"
Set-Location $InstallDir

$pyExe = $null
if (Get-Command py -ErrorAction SilentlyContinue) {
    $pyExe = (& py -3 -c "import sys; print(sys.executable)").Trim()
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $pyExe = (Get-Command python).Source
}
if (-not $pyExe) { throw "Python 3.9+ is required (https://www.python.org/downloads/)" }
& $pyExe -c "import sys; assert sys.version_info >= (3, 9), sys.version; print('Python', sys.version.split()[0])"
if ($LASTEXITCODE -ne 0) { throw "Python 3.9+ is required" }

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "==> creating virtualenv"
    & $pyExe -m venv .venv
}
$venvPy = Join-Path $InstallDir ".venv\Scripts\python.exe"
Write-Host "==> installing requirements"
& $venvPy -m pip install --quiet --upgrade pip
& $venvPy -m pip install --quiet -r requirements.txt
Write-Host "==> installing Playwright Chromium"
& $venvPy -m playwright install chromium

Write-Host "==> checking configuration"
& $venvPy booker.py check
Write-Host ""
Write-Host "Next: dry run (no booking):  .venv\Scripts\python.exe booker.py run --dry-run"
Write-Host "Then schedule it:            powershell -ExecutionPolicy Bypass -File deploy\windows\install_task.ps1"
