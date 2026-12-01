"""Создаёт (или пересоздаёт) JetStream-стрим для доменных событий.

Сервисы публикуют события в стрим `CONSULTANT` с subject'ами из contracts/asyncapi.yaml:
`documents.>`, `ingest.>`, `access.>`, `chat.>`, `models.>`. Без подходящего стрима
publish падает с `NoStreamResponseError`, а консьюмеры — с `NotFoundError`.

Использование (dev):  python scripts/ensure_nats_stream.py
Пересоздание:         python scripts/ensure_nats_stream.py --recreate
"""

from __future__ import annotations

import asyncio
import os
import sys

import nats
from nats.js.api import StreamConfig

# access.* живёт в собственном стриме ACCESS_EVENTS, который создаёт сам сервис.
SUBJECTS = ["events.>", "documents.>", "ingest.>", "access.>", "chat.>", "models.>"]


async def main() -> int:
    stream = os.getenv("NATS_STREAM", "CONSULTANT")
    url = os.getenv("NATS_URL", "nats://localhost:4222")
    recreate = "--recreate" in sys.argv

    try:
        connection = await nats.connect(url, connect_timeout=3)
    except Exception as exc:  # noqa: BLE001 — инфраструктура может быть не поднята
        print(f"NATS недоступен ({url}): {exc}")
        return 1

    try:
        js = connection.jetstream()
        exists = True
        try:
            await js.stream_info(stream)
        except Exception:  # noqa: BLE001 — стрима нет
            exists = False

        if exists and recreate:
            await js.delete_stream(stream)
            exists = False

        if exists:
            await js.update_stream(StreamConfig(name=stream, subjects=SUBJECTS))
            print(f"стрим {stream} обновлён: {SUBJECTS}")
        else:
            await js.add_stream(name=stream, subjects=SUBJECTS)
            print(f"стрим {stream} создан: {SUBJECTS}")
    finally:
        await connection.drain()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
