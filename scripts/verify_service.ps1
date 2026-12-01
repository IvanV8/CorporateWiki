# Поднимает сервис из worktree, применяет миграции, гоняет приёмку и surface, затем гасит.
# Использование:
#   powershell -File scripts/verify_service.ps1 -Service access
#   powershell -File scripts/verify_service.ps1 -Service documents -Port 8082 -Migrate
#   powershell -File scripts/verify_service.ps1 -Service models -Port 8086

param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("access", "documents", "models", "ingest", "retrieval", "chat", "audit", "gateway")]
    [string]$Service,

    [int]$Port = 0,
    [string]$Root = "",
    [switch]$Migrate
)

$ErrorActionPreference = "Stop"
$scriptRoot = Split-Path -Parent $PSScriptRoot
if (-not $Root) {
    $candidate = Join-Path (Split-Path -Parent $scriptRoot) "wt-$Service"
    $Root = if (Test-Path $candidate) { $candidate } else { $scriptRoot }
}

$serviceDir = Join-Path $Root "services\$Service"
$venvPython = Join-Path $scriptRoot ".venv\Scripts\python.exe"
$python = if (Test-Path $venvPython) { $venvPython } else { "python" }

if (-not (Test-Path $serviceDir)) {
    Write-Host "Нет каталога $serviceDir — сервис не реализован." -ForegroundColor Yellow
    exit 2
}

if (-not $Port) {
    $Port = switch ($Service) {
        "access" { 8081 }
        "documents" { 8082 }
        "chat" { 8083 }
        "retrieval" { 8084 }
        "ingest" { 8085 }
        "models" { 8086 }
        "audit" { 8087 }
        "gateway" { 8080 }
        default { 8099 }
    }
}

# Общие dev-настройки: не перетирают то, что уже задано в окружении.
$defaults = @{
    ENV                    = "dev"
    LOG_LEVEL              = "INFO"
    AUTH_DEV_MODE          = "true"
    ACT_AUDIENCE           = "consultant-internal"
    REDIS_URL              = "redis://localhost:6379/0"
    NATS_URL               = "nats://localhost:4222"
    S3_ENDPOINT            = "http://localhost:9000"
    S3_ENDPOINT_URL        = "http://localhost:9000"
    S3_REGION              = "us-east-1"
    S3_BUCKET              = "docs"
    S3_ACCESS_KEY          = "test"
    S3_SECRET_KEY          = "test"
    ACCESS_DATABASE_URL    = "postgresql+asyncpg://consultant:consultant@localhost:5432/access"
    DOCUMENTS_DATABASE_URL = "postgresql+asyncpg://consultant:consultant@localhost:5432/docs"
    CHAT_DATABASE_URL      = "postgresql+asyncpg://consultant:consultant@localhost:5432/chat"
    RETRIEVAL_DATABASE_URL = "postgresql+asyncpg://consultant:consultant@localhost:5432/index"
    INGEST_DATABASE_URL    = "postgresql+asyncpg://consultant:consultant@localhost:5432/ingest"
    AUDIT_DATABASE_URL     = "postgresql+asyncpg://consultant:consultant@localhost:5432/audit"
    MODELS_URL             = "http://localhost:8090"
    DEV_USERS              = "admin:admin:admin"
    OIDC_ENABLED           = "false"
    ALLOWED_ORIGINS        = '["http://localhost:8080","http://localhost:3000"]'
    MODELS_CONFIG          = '[{"id":"qwen2.5-14b-instruct","kind":"chat","runtime":"mock","url":"http://localhost:8090","is_default":true},{"id":"bge-m3","kind":"embedding","runtime":"mock","url":"http://localhost:8090","dimension":1024,"is_default":true},{"id":"bge-reranker-v2-m3","kind":"rerank","runtime":"mock","url":"http://localhost:8090","is_default":true}]' 
}
foreach ($key in $defaults.Keys) {
    if (-not (Test-Path "env:$key")) { Set-Item "env:$key" $defaults[$key] }
}

# Каждый сервис получает свою БД в переменной DATABASE_URL.
$dbUrl = switch ($Service) {
    "access" { $env:ACCESS_DATABASE_URL }
    "documents" { $env:DOCUMENTS_DATABASE_URL }
    "chat" { $env:CHAT_DATABASE_URL }
    "retrieval" { $env:RETRIEVAL_DATABASE_URL }
    "ingest" { $env:INGEST_DATABASE_URL }
    "audit" { $env:AUDIT_DATABASE_URL }
    default { "" }
}
if ($dbUrl) { $env:DATABASE_URL = $dbUrl }

$env:PYTHONIOENCODING = "utf-8"
# Dev-ключи act-токенов: общие для всех сервисов, лежат в deploy/dev-keys (gitignored).
$keysRaw = & $python (Join-Path $scriptRoot "scripts\dev_act_keys.py")
$keys = $keysRaw | ConvertFrom-Json
$env:ACT_SIGNING_KID = $keys.kid
$env:ACT_PRIVATE_KEYS = ($keys.private | ConvertTo-Json -Compress)
$env:ACT_KEYS = ($keys.public | ConvertTo-Json -Compress)
# Песочница не даёт писать во временные каталоги вне workspace — уводим их внутрь.
$tmpDir = Join-Path $scriptRoot ".verify-tmp"
$ruffCache = Join-Path $scriptRoot ".ruff-cache"
New-Item -ItemType Directory -Force $tmpDir, $ruffCache | Out-Null
$env:TMP = $tmpDir; $env:TEMP = $tmpDir; $env:RUFF_CACHE_DIR = $ruffCache
$env:RETRY_PATH = Join-Path $tmpDir "audit-retry.sqlite3"
$baseUrl = "http://127.0.0.1:$Port"
$logOut = Join-Path $serviceDir "verify.out.log"
$logErr = Join-Path $serviceDir "verify.err.log"

# Контейнер сервиса занимает тот же порт — останавливаем его на время приёмки.
$composeFile = Join-Path $scriptRoot "deploy\docker-compose.yml"
if ((Test-Path $composeFile) -and (Get-Command docker -ErrorAction SilentlyContinue)) {
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "SilentlyContinue"
    $known = & docker compose -f $composeFile config --services
    if ($known -contains $Service) { & docker compose -f $composeFile stop $Service | Out-Null }
    $ErrorActionPreference = $prevEap
}

Push-Location $serviceDir
try {
    if ($Migrate -or (Test-Path (Join-Path $serviceDir "alembic.ini"))) {
        Write-Host "Миграции..." -ForegroundColor Cyan
        & $python -m alembic upgrade head 2>&1 | Select-Object -Last 5
        if ($LASTEXITCODE -ne 0) {
            Write-Host "Миграции не применились." -ForegroundColor Red
            exit 1
        }
    }

    Write-Host "Запуск $Service на $baseUrl ..." -ForegroundColor Cyan
    $proc = Start-Process -FilePath $python `
        -ArgumentList "-m", "uvicorn", "app.main:app", "--port", "$Port" `
        -WorkingDirectory $serviceDir -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput $logOut -RedirectStandardError $logErr

    $ready = $false
    for ($i = 0; $i -lt 45; $i++) {
        Start-Sleep -Seconds 1
        try {
            $response = Invoke-WebRequest -Uri "$baseUrl/healthz" -TimeoutSec 2 -UseBasicParsing
            if ($response.StatusCode -eq 200) { $ready = $true; break }
        } catch {
            if ($proc.HasExited) { break }
        }
    }

    if (-not $ready) {
        Write-Host "Сервис не поднялся. stderr:" -ForegroundColor Red
        Get-Content $logErr -Tail 25 -ErrorAction SilentlyContinue
        exit 1
    }

    $env:BASE_URL = $baseUrl
    Write-Host "`n=== Приёмка: $Service ===" -ForegroundColor Cyan
    & $python -m pytest (Join-Path $scriptRoot "tests\acceptance") -m $Service -v
    $pytestExit = $LASTEXITCODE

    Write-Host "`n=== Surface: $Service ===" -ForegroundColor Cyan
    & $python (Join-Path $scriptRoot "scripts\check_contract_surface.py") $Service --base-url $baseUrl
    $surfaceExit = $LASTEXITCODE

    Write-Host "`n=== Ruff: $Service ===" -ForegroundColor Cyan
    & $python -m ruff check --no-cache (Join-Path $serviceDir "app") (Join-Path $serviceDir "tests") 2>&1 | Select-Object -Last 5
    $ruffExit = $LASTEXITCODE

    Write-Host ""
    if ($pytestExit -eq 0 -and $surfaceExit -eq 0 -and $ruffExit -eq 0) {
        Write-Host "PASS: $Service принят." -ForegroundColor Green
        exit 0
    }
    Write-Host "FAIL: pytest=$pytestExit surface=$surfaceExit ruff=$ruffExit" -ForegroundColor Red
    exit 1
}
finally {
    if ($proc -and -not $proc.HasExited) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue }
    Pop-Location
}
