Ты устанавливаешь и проверяешь стек обучения на Windows 11. Работай только в текущем каталоге
(`train-win`), репозиторий не трогай.

## Железо и факты (проверено лидом)

- GPU: AMD Radeon RX 6800 XT, 16 ГБ, gfx1030 (RDNA2). Драйвер Adrenalin 32.0.21030.2001.
- ОС: Windows 11 UEFI. Python: 3.13 (`C:\Program Files\Python3\python.exe`) и 3.14.
- AMD публикует **Windows-колёса**:
  - `torch==2.15.0+rocm10.2.0` — индекс `https://stable.repo.amd.com/rocm/pytorch/whl-next/`;
  - runtime `rocm`, `rocm-bootstrap`, `rocm-sdk-core`, `rocm-sdk-device-gfx1030` — индекс
    `https://stable.repo.amd.com/rocm/core/whl-next/`;
  - `amd-torch-device-gfx1030==2.15.0+rocm10.2.0` — `https://stable.repo.amd.com/rocm/pytorch/whl-next/amd-torch-device-gfx1030/`.
- Важно: `--index-url` должен указывать на **корень** `.../whl-next/`, а не на `.../whl-next/torch/`
  (иначе pip видит «versions: none»). Добавляй `--trusted-host stable.repo.amd.com`
  и `--keyring-provider disabled`.
- `rocm-sdk-device-gfx1030` на PyPI — заглушка 0.0.1.dev0, настоящие пакеты только на AMD-индексе.

## Задача

1. Создай venv `.venv` на Python 3.13 в текущем каталоге.
2. **Путь A (приоритет): ROCm-on-Windows.** Поставь torch и device-пакет по инструкции выше,
   затем проверь:
   ```python
   import torch; print(torch.__version__, torch.version.hip, torch.cuda.is_available(), torch.cuda.get_device_name(0))
   ```
   Если GPU виден — выполни реальный шаг обучения:
   - модель `Qwen/Qwen2.5-0.5B-Instruct`, LoRA (r=16, alpha=32), batch 1, seq 512, 10 шагов,
     `transformers` + `peft` + `trl`, fp16/bf16;
   - замерь: `s/step`, пик VRAM (ГБ), loss на шаге 1 и 10, устройство.
3. **Путь B (fallback): DirectML.** Если A не заработал после двух разных попыток и разбора ошибки —
   поставь `torch-directml`, повтори тот же LoRA-шаг, зафиксируй ограничения (какие операции ушли на CPU,
   скорость, поддержка bf16/оптимизатора). DirectML — приемлемый демо-путь, но не продакшн.
4. **Инференс.** Поставь `llama.cpp` с Vulkan (или Ollama) и проверь генерацию на
   `Qwen2.5-0.5B-Instruct` GGUF: устройство, tokens/s, VRAM. Большие веса (7B/14B) **не скачивай**.
5. Не устанавливай CUDA, не меняй системный PATH, не требуй прав администратора,
   суммарный объём загрузок — до 8 ГБ.

## Дисциплина доказательств (обязательно)

- Каждое утверждение в отчёте подтверждай: точная команда + файл лога в `logs/` + числа.
- Логи: `logs/A-torch.log`, `logs/A-train.log`, `logs/B-directml.log`, `logs/inference.log`.
- Если что-то не работает — пиши это прямо, прикладывай текст ошибки и что пробовал.
- Запрещено писать «работает», если нет строки лога с устройствами/шагами/метриками.
- Скрипты сохраняй в `scripts/`, инструкцию запуска — в `README.md`, итог — в `REPORT.md`.

## Формат отчёта

```
Статус: done | partial | blocked
Путь: ROCm-Windows | DirectML
torch: <версия> | hip: <версия> | device: <имя GPU>
LoRA-шаг: <s/step>, VRAM <ГБ>, loss 1→10
Инференс: <движок>, <tokens/s>, VRAM <ГБ>
Ограничения: <честно>
Логи: <файлы>
```
