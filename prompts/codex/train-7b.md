Проведи эксперимент: влезает ли **7B** в 16 ГБ на Windows-ROCm. Работай в текущем каталоге
(`train-win`), репозиторий не трогай. Стек уже установлен и проверен (torch 2.15.0+rocm10.2.0,
HIP 7.17, RX 6800 XT, venv `.venv`, скрипты в `scripts/`).

## Гипотезы, которые нужно проверить

1. **7B LoRA fp16** (Qwen2.5-7B-Instruct) на 16 ГБ — влезает или OOM? Ожидание лида: на грани,
   вероятен OOM даже с gradient checkpointing, потому что только веса ~15.2 ГБ.
2. **QLoRA 4-bit** на Windows-ROCm — работает ли `bitsandbytes`? Ожидание: скорее нет
   (Windows-сборок bnb для ROCm официально нет), но проверить обязательно.
3. **Инференс 7B и 14B** в 4-bit через llama.cpp Vulkan — работает ли и с какой скоростью.

## Порядок (не переставлять)

### E1. 7B LoRA fp16

- Скачай Qwen2.5-7B-Instruct (safetensors, ~15 ГБ) через существующий `scripts/download_hf_file.py`
  с resume и проверкой SHA-256. При обрывах — диапазоны, как в прошлый раз.
- Запусти LoRA: batch 1, seq 512, r=16, alpha=32, fp16, `gradient_checkpointing=True`, 5 шагов.
- Запиши в лог: `total_memory` устройства, `max_memory_allocated`, `max_memory_reserved`,
  секунды на шаг, loss на каждом шаге.
- Если OOM — сохрани **полный traceback** и попробуй seq 256 (один повтор).

### E2. QLoRA 4-bit

- `pip install bitsandbytes` → проверь `import bitsandbytes`, затем 4-bit загрузку 7B
  (`BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4")`).
- Если падает — приложи точный текст ошибки (не пересказ), укажи, на каком шаге.
- Если работает — 5 шагов QLoRA, замерь VRAM и s/step.

### E3. Инференс 7B/14B Q4_K_M через llama.cpp Vulkan

- Скачай GGUF: Qwen2.5-7B-Instruct Q4_K_M (~4.7 ГБ) и Qwen2.5-14B-Instruct Q4_K_M (~9 ГБ).
- Для каждой модели: `--list-devices`, число слоёв на GPU, tok/s генерации, токены/с,
  пик VRAM процесса (WDDM), 2–3 реальных вопроса про отпуска/командировки.

## Ограничения

- Суммарно не более **30 ГБ** загрузок. Никакого CUDA, прав администратора, изменения PATH.
- Не трогай `..\default-workspace` и другие каталоги.
- Если скачивание стоит >20 минут без прогресса — переключайся на прямые HTTPS-диапазоны,
  не жди молча.

## Дисциплина доказательств

- Каждое утверждение — команда + лог + число. Логи: `logs/E1-7b-lora.log`,
  `logs/E2-qlora.log`, `logs/E3-inference-7b.log`, `logs/E3-inference-14b.log`.
- «Влезает» = есть строка с `max_memory_allocated` и завершёнными шагами.
- «Не влезает» = полный traceback `CUDA out of memory` (или ROCm-аналог), без сокращений.
- Итог — `REPORT-7B.md`: таблица «эксперимент / результат / VRAM / s-шаг / вывод».
- Скрипты и параметры — в `scripts/`, чтобы я мог повторить одной командой.

## Формат отчёта

```
E1 7B fp16 LoRA: <ok|OOM>, VRAM <ГБ>, s/step, seq
E2 QLoRA: <ok|нет bnb|ошибка>, текст ошибки (кратко), VRAM
E3 7B Q4: <tok/s>, слоёв на GPU, VRAM
E3 14B Q4: <tok/s>, слоёв на GPU, VRAM
Вывод: <что реально доступно на 16 ГБ, а что только на Linux>
```
