# Builds dist\Obliterated.exe with PyInstaller. Run from the repository root:
#   powershell -ExecutionPolicy Bypass -File scripts\build.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root

function Invoke-Step([string]$name, [scriptblock]$step) {
    & $step
    if ($LASTEXITCODE) { throw "$name başarısız (çıkış kodu $LASTEXITCODE); derleme durduruldu." }
}

if (-not (Test-Path .venv)) { Invoke-Step "venv" { py -3.12 -m venv .venv } }
Invoke-Step "pip" { .\.venv\Scripts\python.exe -m pip install -q -e ".[dev]" }
Invoke-Step "testler" { .\.venv\Scripts\python.exe -m pytest -q }

# Never smoke-test a stale exe from an earlier build.
if (Test-Path dist\Obliterated.exe) { Remove-Item dist\Obliterated.exe -Force }

$pyiArgs = @("--noconfirm", "--onefile", "--name", "Obliterated", "--collect-all", "textual",
             "--paths", ".", "scripts\launch.py")
# Bundle Clodex when it is installed, so /clodex works inside the exe.
$clodex = Join-Path $env:LOCALAPPDATA "Programs\Clodex\Lib\site-packages"
if (Test-Path (Join-Path $clodex "clodex")) { $pyiArgs += @("--paths", $clodex, "--collect-all", "clodex") }
Invoke-Step "PyInstaller" { .\.venv\Scripts\pyinstaller.exe @pyiArgs }
Invoke-Step "exe --check" { .\dist\Obliterated.exe --check }
Write-Host "Hazır: dist\Obliterated.exe"
