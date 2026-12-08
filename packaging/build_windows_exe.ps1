# Build standalone Windows LocalCryptoAnalyst.exe using PyInstaller (requires Python 3.12)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    py -3.12 -m venv .venv
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

.\.venv\Scripts\python.exe -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

.\.venv\Scripts\python.exe -m pip install -e . pyinstaller
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

.\.venv\Scripts\pyinstaller.exe --clean --noconfirm packaging\LocalCryptoAnalyst.spec
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if (-not (Test-Path "dist\LocalCryptoAnalyst.exe")) {
    Write-Error "Build failed: dist\LocalCryptoAnalyst.exe not found"
    exit 1
}

Write-Host ""
Write-Host "Build completed: dist\LocalCryptoAnalyst.exe" -ForegroundColor Green
