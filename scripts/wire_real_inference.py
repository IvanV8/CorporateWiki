"""Переключает models на реальный хост-инференс (llama.cpp Vulkan) и чат — на эту модель."""

from __future__ import annotations

import io
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATH = ROOT / "deploy" / "docker-compose.yml"

MODELS_CONFIG = (
    '[{"id":"qwen2.5-7b-instruct","kind":"chat","runtime":"vllm",'
    '"url":"http://host.docker.internal:8093","is_default":true,"context_window":4096},'
    '{"id":"qwen2.5-14b-instruct","kind":"chat","runtime":"mock",'
    '"url":"http://models-mock:8090","is_default":false},'
    '{"id":"bge-m3","kind":"embedding","runtime":"mock","url":"http://models-mock:8090",'
    '"dimension":1024,"is_default":true},'
    '{"id":"bge-reranker-v2-m3","kind":"rerank","runtime":"mock",'
    '"url":"http://models-mock:8090","is_default":true}]'
)


def main() -> int:
    text = io.open(PATH, encoding="utf-8").read()
    start = text.index("      MODELS_CONFIG: '")
    end = text.index("\n", start)
    line = text[start:end]
    replacement = f"      MODELS_CONFIG: '{MODELS_CONFIG}'"
    if line.strip() == replacement.strip():
        print("models config уже обновлён")
    else:
        text = text[:start] + replacement + text[end:]
        print("models config обновлён")

    if '      MODEL: "qwen2.5-7b-instruct"' not in text:
        old_chat = "      DOCUMENTS_URL: http://documents:8082\n    ports:\n      - \"8083:8083\""
        new_chat = (
            "      DOCUMENTS_URL: http://documents:8082\n"
            '      MODEL: "qwen2.5-7b-instruct"\n'
            "    ports:\n      - \"8083:8083\""
        )
        if old_chat in text:
            text = text.replace(old_chat, new_chat, 1)
            print("chat MODEL обновлён")
        else:
            print("chat MODEL: не найден якорь, пропущено")

    io.open(PATH, "w", encoding="utf-8").write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
