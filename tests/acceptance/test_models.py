"""Приёмка models: реестр, эмбеддинги, rerank, стриминг.

Гоняется и против реального сервиса, и против tools/mocks/models_mock.py —
это проверяет взаимозаменяемость мока (BASE_URL=http://localhost:8090).

Сервис требует act-токен или dev-заголовок, поэтому используется фикстура `admin`
(она добавляет X-Dev-User). Модели должны быть зарегистрированы через MODELS_CONFIG
и указывать на запущенный рантайм (в dev — мок на :8090).
"""

import json
import math

import pytest

pytestmark = pytest.mark.models


def _embedding(client, text: str) -> list[float]:
    response = client.post("/v1/embeddings", json={"model": "bge-m3", "input": [text]})
    assert response.status_code == 200, response.text
    return response.json()["data"][0]["embedding"]


def test_list_models(admin) -> None:
    response = admin.get("/v1/models")
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    kinds = {item["kind"] for item in items}
    assert {"chat", "embedding", "rerank"} <= kinds
    assert all(item["status"] in {"ready", "loading", "degraded", "down"} for item in items)


def test_embeddings_shape(admin) -> None:
    vector = _embedding(admin, "отпуск без сохранения заработной платы")
    assert len(vector) >= 256
    norm = math.sqrt(sum(value * value for value in vector))
    assert abs(norm - 1.0) < 0.05, f"вектор должен быть L2-нормализован, норма={norm}"

    again = _embedding(admin, "отпуск без сохранения заработной платы")
    assert again == vector, "эмбеддинг обязан быть детерминированным при той же модели"

    other = _embedding(admin, "совершенно другой текст про бюджеты")
    assert other != vector


def test_embeddings_batch_limit(admin) -> None:
    response = admin.post(
        "/v1/embeddings", json={"model": "bge-m3", "input": [f"текст {i}" for i in range(129)]}
    )
    assert response.status_code == 422, "батч больше 128 должен отклоняться"


def test_rerank_order(admin) -> None:
    response = admin.post(
        "/v1/rerank",
        json={
            "model": "bge-reranker-v2-m3",
            "query": "отпуск без сохранения зарплаты",
            "documents": [
                {"id": "a", "text": "Порядок выплаты премий сотрудникам"},
                {"id": "b", "text": "Отпуск без сохранения заработной платы до 14 дней"},
                {"id": "c", "text": "Инструкция по охране труда"},
            ],
            "top_n": 2,
        },
    )
    assert response.status_code == 200, response.text
    results = response.json()["results"]
    assert len(results) == 2
    assert [item["rank"] for item in results] == [1, 2]
    assert results[0]["id"] == "b", "релевантный документ обязан быть первым"
    assert results[0]["score"] >= results[1]["score"]


def test_chat_non_stream(admin) -> None:
    response = admin.post(
        "/v1/chat/completions",
        json={
            "model": "qwen2.5-14b-instruct",
            "messages": [{"role": "user", "content": "Сколько дней отпуска без сохранения оплаты?"}],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["choices"][0]["message"]["role"] == "assistant"
    assert body["choices"][0]["message"]["content"].strip()
    usage = body["usage"]
    assert usage["prompt_tokens"] > 0
    assert usage["completion_tokens"] > 0
    assert usage["total_tokens"] >= usage["prompt_tokens"]


def test_chat_stream(admin) -> None:
    chunks = 0
    done = False

    with admin.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "qwen2.5-14b-instruct",
            "stream": True,
            "messages": [{"role": "user", "content": "Что сказано про отпуск?"}],
        },
    ) as response:
        assert response.status_code == 200, response.read().decode(errors="replace")
        for line in response.iter_lines():
            if not line.startswith("data:"):
                continue
            payload = line[len("data:"):].strip()
            if payload == "[DONE]":
                done = True
                break
            chunk = json.loads(payload)
            delta = chunk["choices"][0].get("delta", {}).get("content")
            if delta:
                chunks += 1

    assert done, "поток обязан завершаться [DONE]"
    assert chunks >= 2, f"ожидалось несколько чанков, получено {chunks}"
