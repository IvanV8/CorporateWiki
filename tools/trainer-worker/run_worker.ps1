# Worker starts real QLoRA training on the host (train-win venv).
$root = if ($env:TRAIN_WIN_ROOT) { $env:TRAIN_WIN_ROOT } else { "C:\Users\ibelo\Documents\deepseek-harness\train-win" }
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { throw "train-win venv not found: $python" }
$env:TRAINING_URL = if ($env:TRAINING_URL) { $env:TRAINING_URL } else { "http://127.0.0.1:8089" }
$env:WORKER_TOKEN = if ($env:WORKER_TOKEN) { $env:WORKER_TOKEN } else { "dev-worker-token" }
$env:TRAIN_WIN_ROOT = $root
Write-Host "worker -> $env:TRAINING_URL (models: $root\artifacts)"
& $python -u (Join-Path $PSScriptRoot "worker.py")
