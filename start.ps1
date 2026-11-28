$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
& ".\start.bat"
exit $LASTEXITCODE
