# Copies the built exe to %LOCALAPPDATA%\Programs\Obliterated (the v1 install location).
$ErrorActionPreference = "Stop"
$target = Join-Path $env:LOCALAPPDATA "Programs\Obliterated"
New-Item -ItemType Directory -Force $target | Out-Null
Copy-Item (Join-Path (Split-Path $PSScriptRoot -Parent) "dist\Obliterated.exe") $target -Force
Write-Host "Kuruldu: $target\Obliterated.exe"
