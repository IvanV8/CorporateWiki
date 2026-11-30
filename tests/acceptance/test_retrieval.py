"""Приёмка retrieval: индексация, гибридный поиск, ACL, атомарный swap.

Критерии — docs/briefs/04-retrieval.md. Сервис поднимается с БД `index` (pgvector)
и моком моделей на :8090 — эмбеддинги детерминированные, поэтому проверяем
лексическую ветку и ACL, а не «семантическое качество».
"""

import hashlib
import uuid

import httpx
import pytest

from conftest import mint_act_token

pytestmark = pytest.mark.retrieval

MODELS_URL = "http://localhost:8090"


def _embed(text: str) -> list[float]:
    response = httpx.post(
        f"{MODELS_URL}/v1/embeddings", json={"model": "bge-m3", "input": [text]}, timeout=20.0
    )
    assert response.status_code == 200, response.text
    return response.json()["data"][0]["embedding"]


def _client(api, spaces: tuple[str, ...]) -> httpx.Client:
    """Клиент, чей act-токен содержит нужные пространства.

    Namespace можно создавать только для пространства из scope токена — иначе 403.
    """
    client = api("acc-admin:admin:" + ",".join(spaces))
    token = mint_act_token(spaces=spaces)
    if token:
        client.headers["X-Act-Token"] = token
    return client


def _chunk(text: str, *, space_id: str, namespace: str, document_id: str | None = None) -> dict:
    chunk_id = f"c-{uuid.uuid4().hex[:12]}"
    document_id = document_id or f"d-{uuid.uuid4().hex[:8]}"
    return {
        "chunk_id": chunk_id,
        "document_id": document_id,
        "version_id": f"v-{uuid.uuid4().hex[:8]}",
        "space_id": space_id,
        "ordinal": 0,
        "heading_path": f"{namespace} > тест",
        "text": text,
        "token_count": len(text) // 4,
        "anchor": f"#chunk-{chunk_id[:8]}",
        "page_from": 1,
        "page_to": 1,
        "char_start": 0,
        "char_end": len(text),
        "content_hash": hashlib.sha256(text.encode()).hexdigest(),
        "embedding": _embed(text),
    }


def _namespace(client: httpx.Client, space_id: str) -> str:
    response = client.post(
        "/v1/index/namespaces",
        json={"space_id": space_id, "generation": uuid.uuid4().hex[:12]},
    )
    assert response.status_code in (200, 201), response.text
    return response.json()["namespace"]


def _publish(client: httpx.Client, namespace: str, chunks: list[dict], alias: str) -> None:
    upsert = client.post(
        f"/v1/index/namespaces/{namespace}/chunks:batchUpsert",
        json={"embedding_model": "bge-m3", "chunks": chunks},
    )
    assert upsert.status_code == 200, upsert.text
    swap = client.post(f"/v1/index/namespaces/{namespace}:swap", json={"alias": alias})
    assert swap.status_code == 200, swap.text


def test_healthz(anon) -> None:
    assert anon.get("/healthz").status_code == 200


def test_index_and_search_lexical(api) -> None:
    space = f"hr-{uuid.uuid4().hex[:6]}"
    client = _client(api, (space,))
    alias = f"space-{space}"
    marker = f"уникальность{uuid.uuid4().hex[:8]}"
    text = f"Положение об отпусках: {marker} регулирует порядок предоставления отпуска."

    namespace = _namespace(client, space)
    _publish(client, namespace, [_chunk(text, space_id=space, namespace=space)], alias)

    response = client.post(
        "/v1/search",
        json={"query": marker, "space_ids": [space], "mode": "hybrid", "top_k": 5},
    )
    assert response.status_code == 200, response.text
    results = response.json()["results"]
    assert results, "лексическая ветка обязана найти точный термин"
    assert any(marker in item.get("text", "") for item in results)
    assert results[0]["rank"] == 1
    assert results[0]["anchor"].startswith("#chunk-")


def test_foreign_space_is_hidden(api) -> None:
    space = f"finance-{uuid.uuid4().hex[:6]}"
    client = _client(api, (space,))
    marker = f"секрет{uuid.uuid4().hex[:8]}"
    namespace = _namespace(client, space)
    _publish(
        client,
        namespace,
        [_chunk(f"Бюджет {marker} согласован.", space_id=space, namespace=space)],
        f"space-{space}",
    )

    # Пользователь без этого пространства: расширить scope через space_ids нельзя.
    viewer = api("acc-viewer:viewer:hr")
    token = mint_act_token(subject="acc-viewer", roles=("viewer",), spaces=("hr",))
    if token:
        viewer.headers["X-Act-Token"] = token

    response = viewer.post(
        "/v1/search", json={"query": marker, "space_ids": [space], "top_k": 5}
    )
    assert response.status_code == 200, response.text
    assert response.json()["results"] == [], "чужое пространство не должно возвращаться"
    assert response.json()["acl_scope"] == [] or space not in response.json()["acl_scope"]


def test_upsert_is_idempotent(api) -> None:
    space = f"hr-{uuid.uuid4().hex[:6]}"
    client = _client(api, (space,))
    namespace = _namespace(client, space)
    chunk = _chunk(f"Идемпотентность {uuid.uuid4().hex[:8]}", space_id=space, namespace=space)

    for _ in range(2):
        response = client.post(
            f"/v1/index/namespaces/{namespace}/chunks:batchUpsert",
            json={"embedding_model": "bge-m3", "chunks": [chunk]},
        )
        assert response.status_code == 200, response.text

    stats = client.get(f"/v1/index/namespaces/{namespace}/stats")
    assert stats.status_code == 200, stats.text
    assert stats.json()["chunk_count"] == 1, "повторный upsert не должен создавать дубль"


def test_swap_switches_alias_atomically(api) -> None:
    space = f"hr-{uuid.uuid4().hex[:6]}"
    client = _client(api, (space,))
    alias = f"space-{space}"
    old_marker = f"старый{uuid.uuid4().hex[:8]}"
    new_marker = f"новый{uuid.uuid4().hex[:8]}"

    first = _namespace(client, space)
    _publish(client, first, [_chunk(f"Версия один {old_marker}", space_id=space, namespace=space)], alias)

    second = _namespace(client, space)
    _publish(client, second, [_chunk(f"Версия два {new_marker}", space_id=space, namespace=space)], alias)

    response = client.post(
        "/v1/search", json={"query": old_marker, "space_ids": [space], "top_k": 5}
    )
    assert response.status_code == 200
    texts = " ".join(item.get("text", "") for item in response.json()["results"])
    assert new_marker in texts, "после swap поиск обязан идти по новому namespace"
    assert old_marker not in texts


def test_search_requires_known_alias(api) -> None:
    client = _client(api, ("hr",))
    response = client.post(
        "/v1/search",
        json={"query": "что-то", "space_ids": [f"нет-такого-{uuid.uuid4().hex[:6]}"]},
    )
    # Пространство вне scope → отказ или пустой результат, но не 500.
    assert response.status_code in (200, 403, 404), response.text
    if response.status_code == 200:
        assert response.json()["results"] == []
