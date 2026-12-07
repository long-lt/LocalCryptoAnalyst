# Build standalone Windows LocalCryptoAnalyst.exe using PyInstaller
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    py -3.12 -m venv .venv
}

.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e . pyinstaller
.\.venv\Scripts\pyinstaller.exe --clean --noconfirm packaging\LocalCryptoAnalyst.spec

Write-Host ""
Write-Host "Build completed: dist\LocalCryptoAnalyst.exe" -ForegroundColor Green
