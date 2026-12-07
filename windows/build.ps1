$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
python -m py_compile app.py
pyinstaller --noconfirm --onefile --windowed --name SteamCacheManager app.py
Write-Host "Build complete: $PSScriptRoot\dist\SteamCacheManager.exe"
