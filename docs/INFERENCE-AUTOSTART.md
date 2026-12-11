# Автозапуск инференса (супервизор вместо дочернего процесса)

**Статус:** работает · проверено 2026-12-11 · Windows, без прав администратора

## Задача

Ночью стенд остался без инференса: llama-server запускались как дочерние процессы
PowerShell-скрипта, и при завершении родителя (перезапуск агента, kill джобы) они гибли.
`schtasks`/`Register-ScheduledTask` в этом окружении недоступны — политика требует прав
администратора (`Access is denied`).

## Решение

Один долгоживущий процесс-супервизор + автозапуск через Startup-папку пользователя:

```
Startup\ViipuriArch-Inference.lnk
   → cmd.exe /c tools\inference\start-supervisor.cmd
       → powershell -File tools\inference\inference-supervisor.ps1
           → llama-server :8093 (chat, активная версия из реестра)
           → llama-server :8094 (bge-m3 embeddings)
           → llama-server :8095 (bge-reranker)
```

Супервизор:

- проверяет `/health` каждые 15 с;
- если процесс умер — поднимает его заново (проверено: рестарт реранкера за ~15–40 с);
- если порт занят чужим процессом — не трогает его;
- ведёт журнал `.local-checks/inference-supervisor.log`;
- держит lock-файл, поэтому второй экземпляр не запускается;
- для chat читает активную версию из реестра и добавляет `--lora`, если активен адаптер.

## Установка

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\inference\install-autostart.ps1
```

Создаёт ярлык в `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup`. Права
администратора не нужны. Удаление — тот же скрипт с `-Uninstall`.

## Управление

```powershell
# гарантировать запуск/проверить здоровье (не блокирует)
.\tools\inference\start_rag_servers.ps1

# разовый старт без цикла
powershell -File .\tools\inference\inference-supervisor.ps1 -Once

# остановить только процессы, запущенные супервизором
powershell -File .\tools\inference\inference-supervisor.ps1 -Stop
```

Журнал: `%LOCALAPPDATA%\ViipuriArch\inference.log` (вывод супервизора) и
`.local-checks\inference-supervisor.log` (события старта/рестарта).

## Проверено

| Проверка | Результат |
|---|---|
| `-Once` поднимает три сервера | 8.3 с, все health 200 |
| автозапуск через ярлык | супервизор pid 28784, lock=28784 |
| kill реранкера (pid 19640) | новый pid 24360, health 200 через ~15–40 с |
| чат после восстановления | 36 событий, ответ с цитатой `[1]` |

## Ограничения

1. Запуск **при входе пользователя**, не до логина: Vulkan-инференсу нужна сессия.
2. Супервизор — процесс пользователя, а не Windows-служба: при завершении сеанса
   инференс останавливается (данные и очередь не страдают).
3. При наличии прав администратора можно дополнительно зарегистрировать задачу:

```powershell
schtasks /Create /TN "ViipuriArch-Inference" /SC ONLOGON /RL HIGHEST ^
  /TR "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File C:\...\tools\inference\inference-supervisor.ps1" /F
```

4. Супервизор не перезапускает Docker-стек — только локальные llama-server.
