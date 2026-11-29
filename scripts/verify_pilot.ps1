# Запускает пилотный сервис, прогоняет приёмочные тесты и surface-проверку, затем гасит его.
# Использование:  powershell -File scripts/verify_pilot.ps1 [-Port 8095]

param(
    [int]$Port = 8095
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$service = Join-Path $root "services/pilot"
$baseUrl = "http://localhost:$Port"

$venvPython = Join-Path $root ".venv\Scripts\python.exe"
$python = if (Test-Path $venvPython) { $venvPython } else { "python" }

if (-not (Test-Path $service)) {
    Write-Host "Нет каталога services/pilot — Codex ещё не реализовал сервис." -ForegroundColor Yellow
    exit 2
}

$env:PYTHONIOENCODING = "utf-8"

Write-Host "Запускаю сервис на $baseUrl ($python) ..." -ForegroundColor Cyan
$proc = Start-Process -FilePath $python `
    -ArgumentList "-m", "uvicorn", "app.main:app", "--port", "$Port" `
    -WorkingDirectory $service -PassThru -WindowStyle Hidden

$ready = $false
try {
    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep -Seconds 1
        try {
            $response = Invoke-WebRequest -Uri "$baseUrl/healthz" -TimeoutSec 2 -UseBasicParsing
            if ($response.StatusCode -eq 200) { $ready = $true; break }
        } catch {
            # сервис ещё поднимается
        }
    }

    if (-not $ready) {
        Write-Host "Сервис не ответил на /healthz за 40 секунд." -ForegroundColor Red
        exit 1
    }

    $env:BASE_URL = $baseUrl

    Write-Host "`n=== Приёмочные тесты (pilot) ===" -ForegroundColor Cyan
    & $python -m pytest "$root/tests/acceptance" -m pilot -v
    $pytestExit = $LASTEXITCODE

    Write-Host "`n=== Surface-проверка контракта ===" -ForegroundColor Cyan
    & $python "$root/scripts/check_contract_surface.py" pilot --base-url $baseUrl
    $surfaceExit = $LASTEXITCODE

    Write-Host ""
    if ($pytestExit -eq 0 -and $surfaceExit -eq 0) {
        Write-Host "PASS: пилот принят, процесс готов к волне 1." -ForegroundColor Green
        exit 0
    }

    Write-Host "FAIL: есть расхождения (pytest=$pytestExit, surface=$surfaceExit)." -ForegroundColor Red
    exit 1
}
finally {
    if ($proc -and -not $proc.HasExited) {
        Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
    }
}
