import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect, initialize
from app.main import Problem, create_app, decode_cursor, encode_cursor, ulid


@pytest.fixture
def client(tmp_path):
    path = str(tmp_path / "pilot.db")
    with TestClient(create_app(Settings(path, True))) as client:
        client.headers["X-Dev-User"] = "alice:admin:hr,finance"
        client.db_path = path
        yield client


def create(client, key=None, **kwargs):
    return client.post("/v1/echo", json={"message": "hello", "space_id": "hr", **kwargs},
                       headers={"Idempotency-Key": key or str(uuid4())})


def test_auth_disabled(tmp_path):
    with TestClient(create_app(Settings(str(tmp_path / "db"), False))) as client:
        for method, path in [("GET", "/v1/echo"), ("POST", "/v1/echo"),
                             ("GET", "/v1/echo/x"), ("DELETE", "/v1/echo/x")]:
            response = client.request(method, path, headers={"X-Dev-User": "alice:admin:hr"})
            assert response.status_code == 401
            assert response.json()["code"] == "VALIDATION_ERROR"
        assert client.get("/healthz").status_code == 200


@pytest.mark.parametrize("header", ["", "alice", "alice::hr", ":admin:hr", "a:b:c:d"])
def test_bad_auth(client, header):
    assert client.get("/v1/echo", headers={"X-Dev-User": header}).status_code == 401


@pytest.mark.parametrize("body", [{}, {"message": "", "space_id": "hr"},
    {"message": "x" * 501, "space_id": "hr"}, {"message": "x", "space_id": "HR"},
    {"message": "x", "space_id": "hr", "extra": True}, {"message": 123, "space_id": "hr"}])
def test_body_validation(client, body):
    response = client.post("/v1/echo", json=body, headers={"Idempotency-Key": str(uuid4())})
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert response.headers["content-type"].startswith("application/problem+json")


def test_key_validation(client):
    response = client.post("/v1/echo", json={"message": "x", "space_id": "hr"})
    assert response.json()["code"] == "MISSING_IDEMPOTENCY_KEY"
    assert create(client, key="bad").json()["code"] == "VALIDATION_ERROR"


def test_acl_create_delete_and_empty_scope(client):
    echo_id = create(client, space_id="finance").json()["id"]
    client.headers["X-Dev-User"] = "bob:viewer:hr"
    assert create(client, space_id="finance").status_code == 404
    assert client.get(f"/v1/echo/{echo_id}").status_code == 404
    assert client.delete(f"/v1/echo/{echo_id}").status_code == 404
    assert client.get("/v1/echo").json()["items"] == []
    client.headers["X-Dev-User"] = "bob:viewer:"
    assert client.get("/v1/echo").json()["items"] == []


def test_replay_actor_scope_delete_restart(client):
    key = str(uuid4())
    first = create(client, key).json()
    replay = create(client, key)
    assert replay.json() == first
    assert replay.headers["Idempotency-Replayed"] == "true"
    assert create(client, key, message="different").json()["code"] == "IDEMPOTENCY_KEY_REUSED"
    client.headers["X-Dev-User"] = "bob:viewer:hr"
    assert create(client, key).json()["id"] != first["id"]
    assert client.delete(f"/v1/echo/{first['id']}").status_code == 204
    assert client.get(f"/v1/echo/{first['id']}").status_code == 410
    assert client.delete(f"/v1/echo/{first['id']}").status_code == 410
    client.headers["X-Dev-User"] = "alice:admin:hr"
    assert create(client, key).json() == first
    initialize(client.db_path)
    with TestClient(create_app(Settings(client.db_path, True))) as restarted:
        restarted.headers["X-Dev-User"] = "alice:admin:hr"
        assert create(restarted, key).json() == first


def test_concurrent_replay(client):
    key = str(uuid4())
    with ThreadPoolExecutor(max_workers=6) as pool:
        responses = list(pool.map(lambda _: create(client, key), range(12)))
    assert {r.status_code for r in responses} == {201}
    assert len({r.json()["id"] for r in responses}) == 1
    with connect(client.db_path) as db:
        assert db.execute("SELECT count(*) FROM echoes").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM idempotency").fetchone()[0] == 1


def test_pagination_ties_deleted_boundary(client):
    ids = [create(client).json()["id"] for _ in range(5)]
    with connect(client.db_path) as db:
        db.execute("UPDATE echoes SET created_at='2026-01-01T00:00:00.000000Z'")
    page = client.get("/v1/echo?limit=2").json()
    collected = [r["id"] for r in page["items"]]
    client.delete(f"/v1/echo/{collected[-1]}")
    while page["next_cursor"]:
        page = client.get("/v1/echo", params={"limit": 2, "cursor": page["next_cursor"]}).json()
        collected.extend(r["id"] for r in page["items"])
    assert collected == sorted(ids, reverse=True)


@pytest.mark.parametrize("cursor", ["!", "", "e30", "W10", "bnVsbA", "WyJhIiwiYiJd"])
def test_invalid_cursor(client, cursor):
    response = client.get("/v1/echo", params={"cursor": cursor})
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_readiness_unavailable(client, monkeypatch):
    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError("unavailable")
    monkeypatch.setattr(sqlite3, "connect", unavailable)
    response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json()["code"] == "STORAGE_UNAVAILABLE"
    assert client.get("/healthz").status_code == 200


def test_cursor_and_ulid():
    ids = {ulid() for _ in range(100)}
    assert len(ids) == 100
    assert all(re.fullmatch(r"[0-7][0-9A-HJKMNP-TV-Z]{25}", value) for value in ids)
    row = {"created_at": "2026-01-01T00:00:00Z", "id": ids.pop()}
    assert decode_cursor(encode_cursor(row)) == (row["created_at"], row["id"])
    with pytest.raises(Problem):
        decode_cursor("bad")


def test_openapi_surface(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert {operation["operationId"] for path in paths.values() for operation in path.values()} == {
        "pilot.healthz", "pilot.readyz", "pilot.createEcho",
        "pilot.listEchoes", "pilot.getEcho", "pilot.deleteEcho"
    }
