# Builds dist\Obliterated.exe with PyInstaller. Run from the repository root:
#   powershell -ExecutionPolicy Bypass -File scripts\build.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
if (-not (Test-Path .venv)) { py -3.12 -m venv .venv }
.\.venv\Scripts\python.exe -m pip install -q -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest -q
if ($LASTEXITCODE) { throw "Testler geçmedi; derleme durduruldu." }
$args = @("--noconfirm", "--onefile", "--name", "Obliterated", "--collect-all", "textual",
          "--paths", ".", "scripts\launch.py")
# Bundle Clodex when it is installed, so /clodex works inside the exe.
$clodex = Join-Path $env:LOCALAPPDATA "Programs\Clodex\Lib\site-packages"
if (Test-Path (Join-Path $clodex "clodex")) { $args += @("--paths", $clodex, "--collect-all", "clodex") }
.\.venv\Scripts\pyinstaller.exe @args
.\dist\Obliterated.exe --check
