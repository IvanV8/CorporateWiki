"""Переключает embedding-модель на реальный bge-m3 (llama.cpp, порт 8094)."""

from __future__ import annotations

import io
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATH = ROOT / "deploy" / "docker-compose.yml"

OLD = (
    '{"id":"bge-m3","kind":"embedding","runtime":"mock","url":"http://models-mock:8090",'
    '"dimension":1024,"is_default":true}'
)
NEW = (
    '{"id":"bge-m3","kind":"embedding","runtime":"vllm",'
    '"url":"http://host.docker.internal:8094","dimension":1024,"is_default":true}'
)


def main() -> int:
    text = io.open(PATH, encoding="utf-8").read()
    if NEW in text:
        print("уже переключено")
        return 0
    if OLD not in text:
        raise SystemExit("не найден конфиг bge-m3")
    io.open(PATH, "w", encoding="utf-8").write(text.replace(OLD, NEW, 1))
    print("bge-m3 -> host.docker.internal:8094")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
