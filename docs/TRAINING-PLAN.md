# План дообучения (SFT / QLoRA) на AMD RX 6800 XT

**Дата:** 2026-12-03 · **Статус:** к исполнению после spike окружения
**Модели:** Qwen2.5-7B-Instruct (основная), Qwen2.5-14B-Instruct (резерв)

---

## 1. Ограничения и вывод

| Параметр | Значение | Следствие |
|---|---|---|
| GPU | RX 6800 XT, 16 ГБ, gfx1030 (RDNA2) | 7B QLoRA — комфортно; 14B — только QLoRA, короткий контекст, риск OOM |
| ОС | Windows + WSL2 Ubuntu 26.04 | ROCm для Windows нет; в WSL2 официально RDNA3, gfx1030 — под вопросом |
| Диск | C: 272 ГБ, F: 807 ГБ свободно | хватает на окружение (~30 ГБ) и артефакты |
| Пользователи | 10 | один GPU-узел, без HA |

**Обязательный spike перед этапом D:** подтвердить, что ROCm видит gfx1030 и PyTorch
считает на нём. Если WSL2 не подходит — нативная Ubuntu (ROCm официально поддерживает
gfx1030) либо аренда GPU только на время обучения.

## 2. Стек обучения

| Слой | Выбор | Почему |
|---|---|---|
| Рантайм | PyTorch (ROCm 6.x build) | единственный рабочий путь на AMD/Linux |
| Тюнинг | `transformers` + `peft` + `trl` (SFTTrainer) | зрелая поддержка LoRA/QLoRA, без CUDA-only зависимостей |
| Квантизация | `bitsandbytes` (ROCm-сборка) / NF4 | 4-bit снижает 7B до ~4.5 ГБ весов |
| Трекинг | свои таблицы + JSONL-логи (MLflow опционально) | меньше инфраструктуры на 10 пользователей |
| Инференс | vLLM (ROCm) с LoRA-адаптером; fallback — llama.cpp/Ollama с adapter | горячая подмена версии без перезапуска |

**Не подходит:** Unsloth (CUDA-only), DirectML на Windows (нет 4-bit и стабильного обучения).

## 3. Гиперпараметры (7B, 16 ГБ)

```yaml
method: qlora
load_in_4bit: true
bnb_4bit_quant_type: nf4
bnb_4bit_compute_dtype: bfloat16      # fp16, если bf16 нестабилен на gfx1030
lora_r: 16
lora_alpha: 32
lora_dropout: 0.05
target_modules: [q_proj, k_proj, v_proj, o_proj, gate_proj, up_proj, down_proj]
learning_rate: 2.0e-4
lr_scheduler: cosine
epochs: 2-3
per_device_train_batch_size: 1
gradient_accumulation_steps: 8
max_seq_length: 2048        # 14B: 1024
gradient_checkpointing: true
warmup_ratio: 0.03
```

Ожидаемая память: 7B QLoRA ≈ **7–9 ГБ**, 14B QLoRA ≈ **12–14 ГБ** (на грани).
Для 14B уменьшать `max_seq_length` до 1024 и `lora_r` до 8.

## 4. Данные

**Формат заказчика:** XLSX, лист «Примеры» (шаблон — `docs/templates/dataset-template.xlsx`).

| Колонка | Обязательна | Описание |
|---|---|---|
| `id` | да | уникальный идентификатор |
| `question` | да | вопрос сотрудника |
| `reference_answer` | да | эталонный ответ (только по документам) |
| `bad_answer` | нет | что ответила модель — для анализа |
| `source_document`, `source_version`, `source_url` | да | откуда взят ответ (для groundedness) |
| `category`, `department` | нет | группировка и метрики по разделам |
| `author`, `status`, `notes` | да | кто автор и статус согласования |

**Подготовка к обучению:** XLSX → JSONL в формате chat:

```json
{"messages":[{"role":"system","content":"Ты корпоративный консультант. Отвечай только по контексту."},
             {"role":"user","content":"..."},
             {"role":"assistant","content":"..."}]}
```

Правила: только `approved`; дедупликация по `question`; разбиение 80/10/10
(train/val/test); минимум **500** примеров для старта, целевое качество — с 1000–2000.
`test` не участвует в обучении и используется в оценке.

## 5. Оценка и гейт деплоя

| Метрика | Как считаем | Порог |
|---|---|---|
| Groundedness | доля утверждений, подтверждённых источниками (ручная/LLM-проверка) | ≥ baseline − 2 п.п. |
| Citation quality | доля ответов с корректной ссылкой на существующий фрагмент | ≥ 0.95 |
| Accuracy на `test` | совпадение ключевых фактов с эталоном | ≥ baseline |
| Refusal | корректный отказ вне библиотеки | не ниже baseline |

Деплой только при выполнении всех порогов и подтверждении `system_admin`.
Откат — смена alias на предыдущую версию, без переиндексации RAG.

## 6. Spike: проверка ROCm (0.5–1 день)

```bash
# в WSL2 Ubuntu (или нативной Ubuntu)
sudo apt update && sudo apt install -y wget gnupg
wget https://repo.radeon.com/amdgpu-install/6.4/ubuntu/jammy/amdgpu-install_6.4_amd64.deb
sudo apt install -y ./amdgpu-install_6.4_amd64.deb
sudo amdgpu-install --usecase=rocm --no-dkms

rocminfo | grep -E "Name|gfx"      # должен появиться gfx1030
rocm-smi                            # видит карту и VRAM

python3 -m venv ~/ft && source ~/ft/bin/activate
pip install torch --index-url https://download.pytorch.org/whl/rocm6.2
python -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0))"
```

**Критерий успеха:** `True` и `AMD Radeon RX 6800 XT`; затем короткий прогон
`SFTTrainer` на 20 примерах без OOM.

**Если WSL2 не видит GPU:** перейти на нативную Ubuntu (тот же диск/второй SSD),
повторить проверку. ROCm для gfx1030 там поддерживается официально.

## 7. Интеграция с приложением

```
dataset (approved, версия) ──▶ training job (GPU) ──▶ артефакт LoRA (S3)
   ──▶ evaluation (baseline vs tuned) ──▶ registry (версия) ──▶ models alias ──▶ chat
```

- `training` публикует прогресс (`training.job.progress.v1`) → web показывает графики;
- `registry` хранит `base_model + adapter + eval_id`; `models` подхватывает alias;
- аудит фиксирует запуск, деплой и откат с версиями датасета и модели.

## 8. Риски

| Риск | Вероятность | Мера |
|---|---|---|
| ROCm в WSL2 не увидит gfx1030 | высокая | нативная Ubuntu; spike до старта этапа D |
| OOM на 14B | средняя | 7B по умолчанию; для 14B seq 1024, r=8 |
| Мало данных (< 500) | средняя | начать с 300 и оценивать; RAG остаётся основным источником фактов |
| Деградация после SFT | средняя | гейт по метрикам + мгновенный откат |
| Медленное обучение на RDNA2 | средняя | 7B QLoRA, 2–3 эпохи, ночные окна |
