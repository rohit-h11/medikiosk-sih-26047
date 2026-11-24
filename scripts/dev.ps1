# MediKiosk - Launch both Backend and Frontend in a single command / terminal
param (
    [switch]$SeparateWindows
)

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RootDir = Split-Path -Parent $ScriptDir

$venvPy = "$RootDir\backend\venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    $venvPy = "python"
}

if ($SeparateWindows) {
    Write-Host "[+] Launching MediKiosk Backend in new window (http://127.0.0.1:8000)..." -ForegroundColor Cyan
    Start-Process powershell -ArgumentList "-NoExit", "-Command", "Set-Location '$RootDir\backend'; & '$venvPy' -X utf8 -m uvicorn app.main:app"
    
    Write-Host "[+] MediKiosk Frontend will start after the backend is ready (http://localhost:3000)..." -ForegroundColor Magenta
    Start-Process powershell -ArgumentList "-NoExit", "-Command", "Set-Location '$RootDir'; npm run dev:frontend:ready"
    return
}

# Unified single-terminal launcher via npm concurrently
Set-Location $RootDir
npm run dev
