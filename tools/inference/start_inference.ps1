# Starts llama.cpp server for the active model version from the registry.
# Usage: .\tools\inference\start_inference.ps1 [-NoRestart]
param(
    [string]$RegistryUrl = "http://127.0.0.1:8092",
    [string]$DevUser = "admin:admin:hr",
    [string]$ModelFile = "qwen2.5-7b-instruct-q4_k_m-00001-of-00002.gguf",
    [int]$Port = 8093,
    [int]$Context = 8192,
    [switch]$NoRestart
)

$root = if ($env:TRAIN_WIN_ROOT) { $env:TRAIN_WIN_ROOT } else { "C:\Users\ibelo\Documents\deepseek-harness\train-win" }
$inference = Join-Path $root "artifacts\inference"
$server = Join-Path $inference "llama-b12898\llama-server.exe"
if (-not (Test-Path $server)) { throw "llama-server not found: $server" }
$model = Join-Path $inference $ModelFile
if (-not (Test-Path $model)) { throw "model not found: $model" }

$loraArgs = @()
try {
    $active = Invoke-RestMethod -Uri "$RegistryUrl/v1/registry/active" -Headers @{ "X-Dev-User" = $DevUser } -TimeoutSec 10
    $deployment = $active.items | Where-Object { $_.alias -eq "consultant" } | Select-Object -First 1
    if ($deployment -and $deployment.kind -eq "adapter") {
        $detail = Invoke-RestMethod -Uri "$RegistryUrl/v1/registry/models/$($deployment.model_version_id)" -Headers @{ "X-Dev-User" = $DevUser } -TimeoutSec 10
        $uri = $detail.artifact_uri
        if ($uri -and $uri.StartsWith("file://")) {
            $path = ([System.Uri]$uri).LocalPath
            $candidates = @(
                (Join-Path $path "adapter.gguf"),
                (Join-Path (Split-Path $path -Parent) "adapter.gguf")
            )
            $lora = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
            if ($lora) {
                $loraArgs = @("--lora", $lora)
                Write-Host "active adapter: v$($deployment.version) -> $lora"
            } else {
                Write-Warning "active adapter has no adapter.gguf next to $path; starting without LoRA"
            }
        }
    } else {
        Write-Host "active version: base (no adapter)"
    }
} catch {
    Write-Warning "registry unavailable ($($_.Exception.Message)); starting without adapter"
}

if (-not $NoRestart) {
    Get-Process llama-server -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
}

$args = @("-m", $model, "--host", "0.0.0.0", "--port", "$Port", "--device", "Vulkan0",
    "-ngl", "99", "-c", "$Context", "--jinja") + $loraArgs
Write-Host "starting llama-server $($args -join ' ')"
& $server @args
