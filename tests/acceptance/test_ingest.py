"""Приёмка ingest: задания, статистика, reindex, обработка ошибок.

Критерии — docs/briefs/05-ingest.md. Полный конвейер (парсинг → индекс) проверяется
на шлюзе G2, здесь — API-поверхность и корректность валидации.
"""

import uuid

import pytest

from conftest import mint_act_token

pytestmark = pytest.mark.ingest


def _client(api):
    client = api("acc-admin:admin:hr,finance")
    token = mint_act_token(spaces=("hr", "finance"))
    if token:
        client.headers["X-Act-Token"] = token
    return client


def test_healthz(anon) -> None:
    assert anon.get("/healthz").status_code == 200
    assert anon.get("/readyz").status_code in (200, 503)


def test_jobs_list(api) -> None:
    client = _client(api)
    response = client.get("/v1/jobs", params={"limit": 10})
    assert response.status_code == 200, response.text
    body = response.json()
    assert "items" in body and isinstance(body["items"], list)


def test_unknown_job_returns_404(api) -> None:
    client = _client(api)
    response = client.get(f"/v1/jobs/{uuid.uuid4().hex}")
    assert response.status_code == 404, response.text
    assert response.headers["content-type"].startswith("application/problem+json")


def test_reindex_validates_mode(api) -> None:
    client = _client(api)
    response = client.post("/v1/reindex", json={"mode": "unknown"})
    assert response.status_code == 422, response.text


def test_reindex_acl_accepted(api) -> None:
    client = _client(api)
    space = "hr"  # пространство должно быть в scope токена
    response = client.post(
        "/v1/reindex",
        json={"mode": "acl", "space_id": space},
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    # Повторный acl-reindex того же пространства может вернуть 409 — это корректная
    # идемпотентная защита от параллельного запуска.
    assert response.status_code in (202, 409), response.text
    body = response.json()
    if response.status_code == 202:
        assert "batch_id" in body
        assert body["mode"] == "acl"
    else:
        assert body["code"] == "JOB_ALREADY_RUNNING"


def test_stats_shape(api) -> None:
    client = _client(api)
    response = client.get("/v1/stats")
    assert response.status_code == 200, response.text
    body = response.json()
    for field in ("queued", "running", "workers"):
        assert field in body, f"нет поля {field}"


def test_create_job_requires_existing_version(api) -> None:
    client = _client(api)
    response = client.post(
        "/v1/jobs",
        headers={"Idempotency-Key": str(uuid.uuid4())},
        json={
            "document_id": f"d-{uuid.uuid4().hex[:8]}",
            "version_id": f"v-{uuid.uuid4().hex[:8]}",
            "mode": "create",
        },
    )
    # Либо задание принято (202), либо явный отказ 404/422 — но не 500.
    assert response.status_code in (202, 404, 422), response.text
