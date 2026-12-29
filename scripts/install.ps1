# SToT self-hosted installer for Windows (no Docker). Needs Python 3.11+ from https://www.python.org/downloads/
# Run:  powershell -ExecutionPolicy Bypass -File scripts\install.ps1
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
$py = $null
foreach ($v in "3.14", "3.13", "3.12", "3.11") {
  try { & py "-$v" --version *> $null; if ($LASTEXITCODE -eq 0) { $py = @("py", "-$v"); break } } catch {}
}
if (-not $py) {
  try { & python --version *> $null; if ($LASTEXITCODE -eq 0) { $py = @("python") } } catch {}
}
if (-not $py) { Write-Host "Python 3.11 or newer is required. Install it from https://www.python.org/downloads/ and run this again."; exit 1 }
Write-Host ("Using " + ($py -join " "))
$exe = $py[0]; $rest = @(); if ($py.Length -gt 1) { $rest = $py[1..($py.Length - 1)] }
& $exe @rest -m venv .venv
& .\.venv\Scripts\python.exe -m pip install --upgrade pip | Out-Null
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
New-Item -ItemType Directory -Force data, backups | Out-Null
Write-Host ""
Write-Host "Installed. FFmpeg is bundled (imageio-ffmpeg and PyAV), so no system FFmpeg is needed."
Write-Host "Optional: download the speech model now:  .\.venv\Scripts\python.exe tools\download_models.py"
Write-Host "Start:  scripts\start.bat"
