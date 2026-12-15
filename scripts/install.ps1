# Copies the built exe to %LOCALAPPDATA%\Programs\Obliterated (the v1 install location).
$ErrorActionPreference = "Stop"
$target = Join-Path $env:LOCALAPPDATA "Programs\Obliterated"
New-Item -ItemType Directory -Force $target | Out-Null
Copy-Item (Join-Path (Split-Path $PSScriptRoot -Parent) "dist\Obliterated.exe") $target -Force
$exe = Join-Path $target "Obliterated.exe"
Write-Host "Kuruldu: $exe"

# Desktop and Start menu shortcuts (recreated on every install so they always point at this exe)
$shell = New-Object -ComObject WScript.Shell
$places = @([Environment]::GetFolderPath("Desktop"), [Environment]::GetFolderPath("Programs"))
foreach ($folder in $places) {
    $link = $shell.CreateShortcut((Join-Path $folder "Obliterated CLI.lnk"))
    $link.TargetPath = $exe
    $link.WorkingDirectory = $target
    $link.IconLocation = "$exe,0"
    $link.Description = "Obliterated CLI: Claude + Codex ekip terminali"
    $link.Save()
    Write-Host "Kısayol: $folder\Obliterated CLI.lnk"
}
