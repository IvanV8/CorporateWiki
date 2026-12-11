# Keeps the three local llama.cpp servers alive: chat (8093), embeddings (8094), reranker (8095).
# Designed to be started by Windows Task Scheduler at logon, so it survives agent/monitor restarts.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\inference\inference-supervisor.ps1
#   ... -Once     check and start missing servers, then exit
#   ... -Stop     stop only the processes this supervisor started
param(
    [int]$Interval = 15,
    [switch]$Once,
    [switch]$Stop
)

$ErrorActionPreference = "Stop"
$root = if ($env:TRAIN_WIN_ROOT) { $env:TRAIN_WIN_ROOT } else { "C:\Users\ibelo\Documents\deepseek-harness\train-win" }
$inference = Join-Path $root "artifacts\inference"
$server = Join-Path $inference "llama-b12898\llama-server.exe"
$stateDir = "C:\Users\ibelo\Documents\deepseek-harness\default-workspace\.local-checks"
New-Item -ItemType Directory -Force -Path $stateDir | Out-Null
$stateFile = Join-Path $stateDir "inference.pids.json"
$logFile = Join-Path $stateDir "inference-supervisor.log"
$lockFile = Join-Path $stateDir "inference-supervisor.lock"
$registry = "http://127.0.0.1:8092"
$devUser = "admin:admin:hr"

function Write-Log([string]$message) {
    $line = "{0:yyyy-MM-dd HH:mm:ss} {1}" -f (Get-Date), $message
    Add-Content -Path $logFile -Value $line -Encoding UTF8
    Write-Host $line
}

function Get-Listening([int]$port) {
    return (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Measure-Object).Count -gt 0
}

function Get-Health([int]$port) {
    try {
        $response = Invoke-WebRequest -Uri "http://127.0.0.1:$port/health" -TimeoutSec 4 -UseBasicParsing
        return $response.StatusCode -eq 200
    } catch {
        return $false
    }
}

function Read-State {
    if (Test-Path $stateFile) {
        try { return Get-Content $stateFile -Raw -Encoding UTF8 | ConvertFrom-Json } catch { }
    }
    return @{}
}

function Save-State($state) {
    $state | ConvertTo-Json -Depth 4 | Set-Content -Path $stateFile -Encoding UTF8
}

function Get-ActiveLora {
    try {
        $active = Invoke-RestMethod -Uri "$registry/v1/registry/active" -Headers @{ "X-Dev-User" = $devUser } -TimeoutSec 5
        $deployment = $active.items | Where-Object { $_.alias -eq "consultant" } | Select-Object -First 1
        if (-not $deployment -or $deployment.kind -ne "adapter") { return $null }
        $detail = Invoke-RestMethod -Uri "$registry/v1/registry/models/$($deployment.model_version_id)" -Headers @{ "X-Dev-User" = $devUser } -TimeoutSec 5
        if (-not $detail.artifact_uri -or -not $detail.artifact_uri.StartsWith("file://")) { return $null }
        $path = ([System.Uri]$detail.artifact_uri).LocalPath
        $candidate = Join-Path $path "adapter.gguf"
        if (Test-Path $candidate) {
            Write-Log "registry: adapter v$($deployment.version) -> $candidate"
            return $candidate
        }
        Write-Log "registry: adapter v$($deployment.version) has no adapter.gguf, starting base"
    } catch {
        Write-Log "registry unavailable: $($_.Exception.Message)"
    }
    return $null
}

$specs = @(
    @{
        Name = "chat"; Port = 8093; Model = "qwen2.5-7b-instruct-q4_k_m-00001-of-00002.gguf"
        Arguments = @("--device", "Vulkan0", "-ngl", "99", "-c", "8192", "--jinja")
        Lora = $true
    },
    @{
        Name = "embed"; Port = 8094; Model = "bge-m3-q8_0.gguf"
        Arguments = @("--device", "Vulkan0", "-ngl", "99", "-c", "8192", "-b", "2048", "-ub", "2048",
            "--embeddings", "--pooling", "cls", "--embd-normalize", "2")
        Lora = $false
    },
    @{
        Name = "rerank"; Port = 8095; Model = "bge-reranker-v2-m3-q8_0.gguf"
        Arguments = @("--device", "Vulkan0", "-ngl", "99", "-c", "16384", "-b", "4096", "-ub", "4096",
            "--reranking", "--pooling", "rank")
        Lora = $false
    }
)

function Start-Server($spec) {
    $arguments = @("-m", (Join-Path $inference $spec.Model), "--host", "0.0.0.0",
        "--port", "$($spec.Port)") + $spec.Arguments
    if ($spec.Lora) {
        $lora = Get-ActiveLora
        if ($lora) { $arguments += @("--lora", $lora) }
    }
    $process = Start-Process -FilePath $server -WorkingDirectory $inference -WindowStyle Hidden `
        -ArgumentList $arguments -PassThru
    Write-Log "started $($spec.Name) pid=$($process.Id) port=$($spec.Port)"
    return $process
}

function Stop-Managed {
    $state = Read-State
    foreach ($property in $state.PSObject.Properties) {
        $pidValue = [int]$property.Value
        $process = Get-Process -Id $pidValue -ErrorAction SilentlyContinue
        if ($process) {
            Write-Log "stopping $($property.Name) pid=$pidValue"
            Stop-Process -Id $pidValue -Force -ErrorAction SilentlyContinue
        }
    }
    if (Test-Path $stateFile) { Remove-Item $stateFile -Force }
}

if ($Stop) {
    Stop-Managed
    if (Test-Path $lockFile) { Remove-Item $lockFile -Force }
    Write-Log "supervisor stopped"
    exit 0
}

# Singleton: only one supervisor loop may run.
if (-not $Once) {
    if (Test-Path $lockFile) {
        $other = Get-Process -Id ([int](Get-Content $lockFile -Raw)) -ErrorAction SilentlyContinue
        if ($other) {
            Write-Log "another supervisor is already running (pid=$($other.Id)), exit"
            exit 0
        }
    }
    Set-Content -Path $lockFile -Value $PID -Encoding ASCII
}

if (-not (Test-Path $server)) {
    Write-Log "missing llama-server: $server"
    exit 1
}

$state = Read-State
$failures = @{}
$running = $true

try {
    while ($running) {
        foreach ($spec in $specs) {
            $name = $spec.Name
            $healthy = Get-Health $spec.Port
            if ($healthy) {
                $failures[$name] = 0
                continue
            }

            $pidValue = 0
            if ($state.PSObject.Properties.Name -contains $name) { $pidValue = [int]$state.$name }
            $process = if ($pidValue) { Get-Process -Id $pidValue -ErrorAction SilentlyContinue } else { $null }

            # Port is taken by a process the supervisor does not own: leave it alone.
            if ((Get-Listening $spec.Port) -and -not $process) {
                if ($failures[$name] -eq 0) {
                    Write-Log "$name port $($spec.Port) is used by an external process, skipping"
                }
                $failures[$name] = ($failures[$name] + 1)
                continue
            }

            if ($process) {
                $failures[$name] = ($failures[$name] + 1)
                if ($failures[$name] -lt 3) { continue }
                Write-Log "$name unhealthy 3 checks, restarting pid=$pidValue"
                Stop-Process -Id $pidValue -Force -ErrorAction SilentlyContinue
            }

            try {
                $started = Start-Server $spec
                $state | Add-Member -NotePropertyName $name -NotePropertyValue $started.Id -Force
                Save-State $state
                $failures[$name] = 0
            } catch {
                Write-Log "failed to start $($name): $($_.Exception.Message)"
            }
        }

        if ($Once) { break }
        Start-Sleep -Seconds $Interval
    }
} finally {
    if (-not $Once -and (Test-Path $lockFile)) {
        $lockValue = Get-Content $lockFile -Raw
        if ([int]$lockValue -eq $PID) { Remove-Item $lockFile -Force }
    }
}
