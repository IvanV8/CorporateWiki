# Реальный инференс: llama.cpp на хосте + registry

**Статус:** работает · проверено 2026-12-09 · 7B Q4_K_M на Vulkan

## Архитектура

```
web → gateway → chat → models → llama-server (хост, Vulkan, порт 8093)
                                   ▲
                        tools/inference/start_inference.ps1
                                   ▲
                              registry (активная версия)
```

- `llama-server` запускается **на хосте**: контейнер GPU не видит.
- `models` проксирует `/v1/chat/completions` в llama.cpp через `host.docker.internal:8093`.
- Супервизор `inference-supervisor.ps1` держит три сервера (chat 8093, embeddings 8094,
  rerank 8095), сам поднимает упавшие и добавляет `--lora`, если в реестре активен адаптер.
  Автозапуск при входе: `install-autostart.ps1` (см. `docs/INFERENCE-AUTOSTART.md`).
- Эмбеддинги и rerank — реальные (bge-m3, bge-reranker), см. `docs/REAL-EMBEDDINGS.md`.

## Запуск

```powershell
# автозапуск при входе (один раз, без прав администратора)
powershell -File .\tools\inference\install-autostart.ps1

# гарантировать запуск и проверить здоровье
.\tools\inference\start_rag_servers.ps1

# разовый запуск без цикла / остановка управляемых процессов
powershell -File .\tools\inference\inference-supervisor.ps1 -Once
powershell -File .\tools\inference\inference-supervisor.ps1 -Stop
```

`start_inference.ps1` остаётся для ручных экспериментов: он блокируется на своём
`llama-server` и не предназначен для постоянной работы.

## Замеры

| Режим | Prompt | Генерация | Примечание |
|---|---|---|---|
| База, 39 токенов | **336 tok/s** | **74 tok/s** | `--device Vulkan0`, 29/29 слоёв |
| База, RAG-промпт ~1400 токенов | — | — | чат отвечает за секунды |
| **Адаптер GGUF-LoRA**, 1400 токенов | **~26 tok/s** (54 с) | — | медленно: LoRA на Vulkan без оптимизированного пути |

Вывод: базовый 7B полностью пригоден для чата; GGUF-LoRA работает, но на Vulkan
теряет скорость prompt-обработки. Для адаптера нужен либо Linux/ROCm-инференс,
либо больший дедлайн и короткий контекст.

## Что изменено

| Файл | Изменение |
|---|---|
| `deploy/docker-compose.yml` | chat `MODEL=qwen2.5-7b-instruct`; models: реальный chat-бэкенд `http://host.docker.internal:8093`, `TTFT_SECONDS=90` |
| `services/chat` | таймауты моделей 120 с / read 90 с; фрагменты контекста ≤1200 символов |
| `tools/inference/start_inference.ps1` | запуск по активной версии реестра, `--lora` для адаптера |
| `train-win/llama.cpp` | shallow-клон для `convert_lora_to_gguf.py` |
| адаптер | `adapter.gguf` (77 МБ) рядом с PEFT-адаптером (154 МБ) |

## Проверка

```
llama-server health 200
chat через gateway: 93 события, 6 цитат
ответ: «…отпуск без сохранения заработной платы … до 14 календарных дней … [1]»
```

## Ограничения

1. **Эмбеддинги и rerank — реальные** (см. docs/REAL-EMBEDDINGS.md); остаётся вопрос переиндексации старых документов при потере S3.
2. **Адаптер медленный на Vulkan** (см. таблицу); для качества нужно сравнение ответов,
   а не только факт загрузки.
3. **Один сервер, один порт**: переключение версии = перезапуск `llama-server`.
4. **`host.docker.internal`** работает только на Docker Desktop (Windows/macOS).
5. Сервер слушает `0.0.0.0` — в локальной сети доступен; в продакшне нужен firewall/внутренний адрес.
