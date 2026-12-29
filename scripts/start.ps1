# Start SToT on this computer: http://localhost:8000   (Ctrl+C stops it)
Set-Location (Split-Path $PSScriptRoot -Parent)
if (-not (Test-Path .\.venv\Scripts\python.exe)) { Write-Host "Run scripts\install.bat first."; exit 1 }
$port = 8000
if (Test-Path .env) { $m = Select-String -Path .env -Pattern '^PORT=(\d+)' | Select-Object -Last 1; if ($m) { $port = $m.Matches[0].Groups[1].Value } }
Write-Host "Open http://localhost:$port  (first run: the one-time setup token is printed below)"
& .\.venv\Scripts\python.exe run.py
