"""Приёмка пилота: контракт, идемпотентность, ACL, пагинация, мягкое удаление.

Критерии — docs/briefs/10-pilot.md. Тесты чёрного ящика: только HTTP.
Запуск: BASE_URL=http://localhost:8095 pytest -m pilot -v
"""

import uuid

import pytest

pytestmark = pytest.mark.pilot


def _key() -> str:
    return str(uuid.uuid4())


def _create(admin, *, message: str, space_id: str, key: str | None = None):
    headers = {"Idempotency-Key": key or _key()}
    return admin.post(
        "/v1/echo", json={"message": message, "space_id": space_id}, headers=headers
    )


def test_healthz_readyz(anon) -> None:
    assert anon.get("/healthz").status_code == 200
    assert anon.get("/readyz").status_code == 200


def test_create_and_get(admin) -> None:
    message = f"пилот-{uuid.uuid4().hex[:8]}"
    created = _create(admin, message=message, space_id="hr")
    assert created.status_code == 201, created.text

    body = created.json()
    assert body["message"] == message
    assert body["space_id"] == "hr"
    assert body["status"] == "queued"
    assert body["id"]
    assert body["created_at"].endswith("Z") or "+" in body["created_at"]

    fetched = admin.get(f"/v1/echo/{body['id']}")
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["id"] == body["id"]
    assert fetched.json()["message"] == message


def test_missing_idempotency_key(admin) -> None:
    response = admin.post("/v1/echo", json={"message": "без ключа", "space_id": "hr"})
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "MISSING_IDEMPOTENCY_KEY"


def test_idempotent_replay(admin) -> None:
    key = _key()
    payload = {"message": f"повтор-{uuid.uuid4().hex[:8]}", "space_id": "hr"}

    first = admin.post("/v1/echo", json=payload, headers={"Idempotency-Key": key})
    assert first.status_code == 201, first.text

    second = admin.post("/v1/echo", json=payload, headers={"Idempotency-Key": key})
    assert second.status_code == 201, second.text
    assert second.json()["id"] == first.json()["id"]
    assert second.headers.get("idempotency-replayed", "").lower() == "true"


def test_idempotency_key_reused(admin) -> None:
    key = _key()
    admin.post(
        "/v1/echo",
        json={"message": f"первое-{uuid.uuid4().hex[:8]}", "space_id": "hr"},
        headers={"Idempotency-Key": key},
    )

    other = admin.post(
        "/v1/echo",
        json={"message": f"второе-{uuid.uuid4().hex[:8]}", "space_id": "hr"},
        headers={"Idempotency-Key": key},
    )
    assert other.status_code == 422, other.text
    assert other.json()["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_foreign_space_hidden(admin, viewer) -> None:
    created = _create(admin, message=f"финансы-{uuid.uuid4().hex[:8]}", space_id="finance")
    assert created.status_code == 201, created.text
    echo_id = created.json()["id"]

    hidden = viewer.get(f"/v1/echo/{echo_id}")
    assert hidden.status_code == 404, "чужое пространство обязано скрываться под 404"

    listed = viewer.get("/v1/echo", params={"limit": 100})
    assert listed.status_code == 200
    assert echo_id not in {item["id"] for item in listed.json()["items"]}


def test_list_pagination(admin) -> None:
    marker = uuid.uuid4().hex[:8]
    created_ids = set()
    for index in range(3):
        response = _create(admin, message=f"пагинация-{marker}-{index}", space_id="hr")
        assert response.status_code == 201, response.text
        created_ids.add(response.json()["id"])

    collected: list[str] = []
    cursor: str | None = None
    for _ in range(30):
        params: dict[str, object] = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        page = admin.get("/v1/echo", params=params)
        assert page.status_code == 200, page.text
        body = page.json()
        collected.extend(item["id"] for item in body["items"])
        cursor = body.get("next_cursor")
        if not cursor:
            break

    assert len(collected) == len(set(collected)), "страницы не должны повторять элементы"
    assert created_ids <= set(collected), "все созданные записи обязаны встречаться в списке"


def test_limit_validation(admin) -> None:
    assert admin.get("/v1/echo", params={"limit": 1000}).status_code == 422
    assert admin.get("/v1/echo", params={"limit": 0}).status_code == 422


def test_delete_then_gone(admin) -> None:
    created = _create(admin, message=f"удаление-{uuid.uuid4().hex[:8]}", space_id="hr")
    assert created.status_code == 201, created.text
    echo_id = created.json()["id"]

    deleted = admin.delete(f"/v1/echo/{echo_id}")
    assert deleted.status_code == 204, deleted.text

    gone = admin.get(f"/v1/echo/{echo_id}")
    assert gone.status_code == 410, gone.text
    assert gone.json()["code"] == "ECHO_DELETED"

    again = admin.delete(f"/v1/echo/{echo_id}")
    assert again.status_code == 410, again.text

    listed = admin.get("/v1/echo", params={"limit": 100})
    assert echo_id not in {item["id"] for item in listed.json()["items"]}


def test_unknown_id(admin) -> None:
    assert admin.get("/v1/echo/01ZZZZZZZZZZZZZZZZZZZZZZZZ").status_code == 404


def test_problem_format(admin) -> None:
    response = admin.get("/v1/echo/01ZZZZZZZZZZZZZZZZZZZZZZZZ")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/problem+json")

    body = response.json()
    assert body["status"] == 404
    assert body["code"] == "ECHO_NOT_FOUND"
    assert body["title"]
    assert body["type"].startswith("http")
