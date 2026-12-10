# Starts bge-m3 embeddings (8094) and bge-reranker (8095) for the real RAG stack.
param(
    [string]$ModelDir = "",
    [int]$EmbedPort = 8094,
    [int]$RerankPort = 8095,
    [string]$EmbedModel = "bge-m3-q8_0.gguf",
    [string]$RerankModel = "bge-reranker-v2-m3-q8_0.gguf"
)

$root = if ($env:TRAIN_WIN_ROOT) { $env:TRAIN_WIN_ROOT } else { "C:\Users\ibelo\Documents\deepseek-harness\train-win" }
if (-not $ModelDir) { $ModelDir = Join-Path $root "artifacts\inference" }
$server = Join-Path $ModelDir "llama-b12898\llama-server.exe"
$logs = Join-Path $root "artifacts\inference"
if (-not (Test-Path $server)) { throw "llama-server not found: $server" }

function Stop-Port([int]$port) {
    Get-CimInstance Win32_Process -Filter "Name='llama-server.exe'" |
        Where-Object { $_.CommandLine -match ":$port" } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 2
}

Stop-Port $EmbedPort
Stop-Port $RerankPort

Write-Host "embeddings: $EmbedModel on :$EmbedPort"
Start-Process -FilePath $server -WorkingDirectory $ModelDir -WindowStyle Hidden -ArgumentList @(
    "-m", (Join-Path $ModelDir $EmbedModel), "--host", "0.0.0.0", "--port", "$EmbedPort",
    "--device", "Vulkan0", "-ngl", "99", "-c", "8192",
    "--embeddings", "--pooling", "cls", "--embd-normalize", "2"
) -RedirectStandardOutput (Join-Path $logs "embed-$EmbedPort.log") -RedirectStandardError (Join-Path $logs "embed-$EmbedPort.err")

Write-Host "reranker: $RerankModel on :$RerankPort (batch 4096)"
Start-Process -FilePath $server -WorkingDirectory $ModelDir -WindowStyle Hidden -ArgumentList @(
    "-m", (Join-Path $ModelDir $RerankModel), "--host", "0.0.0.0", "--port", "$RerankPort",
    "--device", "Vulkan0", "-ngl", "99", "-c", "16384", "-b", "4096", "-ub", "4096",
    "--reranking", "--pooling", "rank"
) -RedirectStandardOutput (Join-Path $logs "rerank-$RerankPort.log") -RedirectStandardError (Join-Path $logs "rerank-$RerankPort.err")

Start-Sleep -Seconds 15
foreach ($port in @($EmbedPort, $RerankPort)) {
    try {
        $status = (Invoke-WebRequest -Uri "http://127.0.0.1:$port/health" -TimeoutSec 5 -UseBasicParsing).StatusCode
        Write-Host "port $port health=$status"
    } catch {
        Write-Warning "port $port is not ready: $($_.Exception.Message)"
    }
}
