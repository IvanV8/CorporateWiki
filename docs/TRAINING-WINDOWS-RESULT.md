# Обучение на Windows: проверка ROCm-стека (2026-12-04)

**Вердикт:** Windows-путь **работает**. ROCm-колёса AMD для gfx1030 ставятся на Windows 11,
PyTorch видит RX 6800 XT и выполняет реальные шаги LoRA на GPU. Нативная Ubuntu для старта
обучения **не требуется** (остаётся рекомендацией для продакшна).

## Что проверено

| Проверка | Результат |
|---|---|
| Python | 3.13.2, venv `train-win/.venv` |
| torch | `2.15.0+rocm10.2.0`, HIP `7.17.26434` |
| Устройство | `torch.cuda.is_available() == True`, `AMD Radeon RX 6800 XT` (gfx1030) |
| LoRA | Qwen2.5-0.5B-Instruct, batch 1, seq 512, r=16, alpha=32, fp16 |
| Шаги | 10/10 на `cuda:0`, среднее **0.28–0.32 с/шаг** |
| VRAM | пик **2.22 ГБ** выделено / 2.29 ГБ зарезервировано |
| Loss | 2.0598 → 0.2225 на одном примере (это запоминание, не качество) |
| Инференс | llama.cpp b12898, Vulkan0, 25/25 слоёв, **164.5 tok/s**, ~0.44 ГБ |
| DirectML | не понадобился (0 шагов) |

Независимая проверка: повторный запуск `scripts/run_lora.ps1` дал ту же траекторию loss,
то же устройство и VRAM (0.282 с/шаг).

## Рецепт установки (Windows, Python 3.13)

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip

# torch: индекс — корень whl-next, а не .../torch/
.\.venv\Scripts\python.exe -m pip install "torch==2.15.0+rocm10.2.0" --no-deps `
  --index-url https://stable.repo.amd.com/rocm/pytorch/whl-next/ `
  --trusted-host stable.repo.amd.com --keyring-provider disabled

# runtime ROCm (rocm[libraries], rocm-bootstrap, rocm-sdk-*) — только из AMD Core
.\.venv\Scripts\python.exe -m pip install "rocm[libraries]~=10.2.0" rocm-bootstrap `
  --index-url https://stable.repo.amd.com/rocm/core/whl-next/ `
  --trusted-host stable.repo.amd.com --keyring-provider disabled

# device-пакет gfx1030
.\.venv\Scripts\python.exe -m pip install "amd-torch-device-gfx1030==2.15.0+rocm10.2.0" --no-deps `
  --index-url https://stable.repo.amd.com/rocm/pytorch/whl-next/amd-torch-device-gfx1030/ `
  --trusted-host stable.repo.amd.com --keyring-provider disabled

# остальные зависимости
.\.venv\Scripts\python.exe -m pip install transformers peft trl datasets accelerate `
  filelock typing-extensions sympy networkx jinja2 fsspec setuptools numpy
```

Проверка:

```powershell
.\.venv\Scripts\python.exe -c "import torch; print(torch.__version__, torch.version.hip, torch.cuda.is_available(), torch.cuda.get_device_name(0))"
```

## Грабли

1. `--index-url .../whl-next/torch/` даёт «versions: none» — нужен корень `.../whl-next/`.
2. `rocm-sdk-device-gfx1030` на PyPI — заглушка `0.0.1.dev0`; настоящие пакеты в AMD Core.
3. Сеть может отдавать `WinError 10013` / `curl (7)` при нестабильном канале —
   качать колёса напрямую и ставить `--no-deps`, как сделано здесь.
4. Модель Qwen 0.5B с HF качалась диапазонами с повторами — нужен resume и проверка SHA-256.

## Чего это не доказывает

- **7B/14B не проверялись.** 7B LoRA в fp16 — примерно 14 ГБ весов + активации: на 16 ГБ
  влезает только с gradient checkpointing и коротким контекстом, на грани OOM.
- **QLoRA не проверялась:** нужен `bitsandbytes` с ROCm-сборкой под Windows; статус неизвестен.
- Loss 0.22 на одном примере — это переобучение на строке, а не качество ответов.
- `gfx1030` отсутствует в валидированной матрице AMD — путь рабочий, но не гарантированный
  вендором; обновление драйвера может сломать.

## Следующие проверки (по возрастанию риска)

1. **7B LoRA fp16**, batch 1, seq 512, gradient checkpointing — замерить VRAM и OOM-границу.
2. **7B QLoRA 4-bit** — проверить, ставится ли bitsandbytes на Windows-ROCm; если нет,
   обучение 7B остаётся на Linux, а Windows — для экспериментов и инференса.
3. **14B** — только инференс в 4-bit (обучение на 16 ГБ нереалистично).
4. Прогнать тот же стек на реальном XLSX-датасете, снять метрики качества.

## Влияние на архитектуру

ADR-11 меняется: Windows + ROCm — **поддерживаемый путь для разработки и отладки обучения**.
Продакшн-обучение по-прежнему лучше на Linux (стабильность драйверов, поддержка bitsandbytes,
воспроизводимость), но это уже не блокер для старта.
