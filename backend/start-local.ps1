$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$databasePath = (Join-Path $PSScriptRoot 'db-seatflow-local.sqlite3').Replace([char]92, [char]47)
$env:DATABASE_URL = "sqlite:///$databasePath"
& .\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8001
