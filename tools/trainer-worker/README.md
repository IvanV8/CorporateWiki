# Trainer worker

Воркер реального обучения: забирает задания у `training` (порт 8089) и обучает
QLoRA/LoRA на GPU хоста (AMD RX 6800 XT, Windows-ROCm). В контейнере GPU недоступен,
поэтому обучение вынесено на хост.

## Запуск

```powershell
# из корня репозитория
.\tools\trainer-worker\run_worker.ps1
```

Использует venv `train-win` (torch 2.15.0+rocm10.2, transformers, peft).
Веса: `Qwen/Qwen2.5-0.5B-Instruct` → `train-win/artifacts/qwen`,
`Qwen/Qwen2.5-7B-Instruct` → `train-win/artifacts/qwen7b`.

## Как работает

1. `POST /internal/v1/training/claim` → задание + снапшот одобренных примеров.
2. Пишет JSONL, обучает QLoRA (NF4, SDPA, gradient checkpointing).
3. Каждый шаг: `:progress` (loss, epoch, VRAM) — эти данные сразу видны в SSE.
4. По завершении: `:finish` с `artifact_uri` (каталог адаптера).
5. Если задание отменили, сервис вернёт `cancelled` — воркер остановится.

## Переменные

| Переменная | По умолчанию |
|---|---|
| `TRAINING_URL` | `http://127.0.0.1:8089` |
| `WORKER_TOKEN` | `dev-worker-token` |
| `TRAIN_WIN_ROOT` | `C:\Users\ibelo\Documents\deepseek-harness\train-win` |
| `POLL_SECONDS` | `5` |
