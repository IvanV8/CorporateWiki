"""Фейковый сервис моделей для параллельной разработки без GPU.

Повторяет контракт contracts/openapi/models-service.yaml в объёме, нужном
retrieval/ingest/chat:
  - POST /v1/chat/completions  (stream и non-stream)
  - POST /v1/embeddings        (детерминированные векторы)
  - POST /v1/rerank            (скоринг по пересечению токенов)
  - GET  /v1/models, /healthz

Детерминированность важна: тесты ретраев и кэша должны быть воспроизводимы.
Запуск: uvicorn models_mock:app --port 8090
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import random
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import FastAPI
from fastapi.responses import StreamingResponse

DIM = int(os.getenv("MOCK_DIM", "1024"))
CHAT_MODEL = os.getenv("MOCK_CHAT_MODEL", "qwen2.5-14b-instruct")
EMB_MODEL = os.getenv("MOCK_EMB_MODEL", "bge-m3")
RERANK_MODEL = os.getenv("MOCK_RERANK_MODEL", "bge-reranker-v2-m3")

app = FastAPI(title="models-mock", version="1.0.0")


def _vector(text: str) -> list[float]:
    seed = int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")
    rnd = random.Random(seed)
    vec = [rnd.uniform(-1.0, 1.0) for _ in range(DIM)]
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def _answer(messages: list[dict[str, Any]]) -> str:
    question = next(
        (m.get("content", "") for m in reversed(messages) if m.get("role") == "user"), ""
    )
    short = question.strip().replace("\n", " ")[:120]
    return (
        f"По загруженным документам: {short or 'вопрос без текста'}. "
        "Соответствующий порядок описан в регламенте [1]."
    )


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/v1/models")
async def models() -> dict[str, Any]:
    return {
        "items": [
            {
                "id": CHAT_MODEL,
                "kind": "chat",
                "runtime": "mock",
                "context_window": 32768,
                "capabilities": ["stream"],
                "status": "ready",
                "is_default": True,
                "max_batch": 1,
            },
            {
                "id": EMB_MODEL,
                "kind": "embedding",
                "runtime": "mock",
                "dimension": DIM,
                "capabilities": [],
                "status": "ready",
                "is_default": True,
                "max_batch": 128,
            },
            {
                "id": RERANK_MODEL,
                "kind": "rerank",
                "runtime": "mock",
                "capabilities": [],
                "status": "ready",
                "is_default": True,
                "max_batch": 100,
            },
        ]
    }


@app.post("/v1/embeddings")
async def embeddings(payload: dict[str, Any]) -> dict[str, Any]:
    raw = payload.get("input")
    texts: list[str] = [raw] if isinstance(raw, str) else list(raw or [])
    if not texts:
        return {"model": EMB_MODEL, "data": [], "usage": {"prompt_tokens": 0, "cache_hits": 0}}
    if len(texts) > 128:
        from fastapi import HTTPException

        raise HTTPException(status_code=422, detail="batch limit is 128")

    data = [
        {"index": i, "embedding": _vector(text), "cached": False}
        for i, text in enumerate(texts)
    ]
    tokens = sum(max(1, len(t) // 4) for t in texts)
    return {
        "model": payload.get("model", EMB_MODEL),
        "data": data,
        "usage": {"prompt_tokens": tokens, "cache_hits": 0},
    }


@app.post("/v1/rerank")
async def rerank(payload: dict[str, Any]) -> dict[str, Any]:
    # Короткие токены (предлоги, союзы) не считаем совпадением: иначе мок «находит» всё.
    query = [token for token in str(payload.get("query", "")).lower().split() if len(token) >= 4]
    docs = payload.get("documents") or []
    scored: list[dict[str, Any]] = []
    for idx, doc in enumerate(docs):
        # Контракт: {id, text}; TEI-совместимые клиенты присылают строки — принимаем оба вида.
        if isinstance(doc, str):
            text, doc_id = doc, str(idx)
        else:
            text, doc_id = str(doc.get("text", "")), str(doc.get("id", idx))
        text = text.lower()
        overlap = sum(1 for token in set(query) if token in text)
        score = overlap / (len(set(query)) or 1)
        scored.append({"id": doc_id, "index": idx, "score": round(score, 4)})

    scored.sort(key=lambda item: (-item["score"], item["index"]))
    top_n = int(payload.get("top_n") or len(scored))
    results = [
        {**item, "rank": rank}
        for rank, item in enumerate(scored[:top_n], start=1)
    ]
    return {"model": payload.get("model", RERANK_MODEL), "results": results}


@app.post("/v1/chat/completions")
async def chat_completions(payload: dict[str, Any]) -> Any:
    messages = payload.get("messages") or []
    model = payload.get("model", CHAT_MODEL)
    completion_id = f"cmpl-{uuid.uuid4().hex[:12]}"
    created = int(time.time())
    text = _answer(messages)
    prompt_tokens = sum(max(1, len(str(m.get("content", ""))) // 4) for m in messages)

    if not payload.get("stream"):
        return {
            "id": completion_id,
            "object": "chat.completion",
            "model": model,
            "created": created,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": max(1, len(text) // 4),
                "total_tokens": prompt_tokens + max(1, len(text) // 4),
            },
            "model_fallback_used": False,
        }

    async def stream() -> AsyncIterator[bytes]:
        for token in text.split(" "):
            chunk = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "model": model,
                "created": created,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"content": token + " "},
                        "finish_reason": None,
                    }
                ],
            }
            yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode()
            time.sleep(0.01)
        yield b"data: [DONE]\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")
