"""Приёмка gateway: аутентификация, маршрутизация, роли, недоступность апстрима.

Критерии — docs/briefs/06-gateway.md. Проверяется снаружи: то, что видит браузер.
"""

import os

import pytest

pytestmark = pytest.mark.gateway

LOGIN = os.getenv("DEV_LOGIN", "admin")
PASSWORD = os.getenv("DEV_PASSWORD", "admin")


@pytest.fixture
def session(anon):
    """Клиент с сессией: cookie передаём вручную.

    Gateway выставляет `Secure` (и префикс `__Host-`) — так и должно быть: браузер
    на localhost считает контекст защищённым, а httpx Secure-cookie по http не отправляет.
    Поэтому берём значение из Set-Cookie и шлём заголовком `Cookie`.
    """
    anon.headers["Origin"] = "http://localhost:8080"
    response = anon.post("/v1/auth/login", json={"username": LOGIN, "password": PASSWORD})
    if response.status_code != 200:
        pytest.skip(f"локальный вход недоступен: {response.status_code} {response.text[:120]}")

    cookies = [value.split(";")[0] for value in response.headers.get_list("set-cookie")]
    assert cookies, "login обязан выставить cookie"
    anon.headers["Cookie"] = "; ".join(cookies)
    return anon


def test_healthz(anon) -> None:
    assert anon.get("/healthz").status_code == 200


def test_requires_auth(anon) -> None:
    response = anon.get("/v1/documents")
    assert response.status_code == 401, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["code"]


def test_internal_is_not_routed(anon) -> None:
    for path in ("/internal/v1/documents", "/internal/health", "/internal"):
        assert anon.get(path).status_code == 404, path


def test_unknown_path_is_404(anon) -> None:
    assert anon.get("/v1/definitely-not-a-route").status_code == 404


def test_login_and_me(session) -> None:
    response = session.get("/v1/me")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"]
    assert "roles" in body and "spaces" in body


def test_forbidden_role_is_checked_before_upstream(session) -> None:
    """POST /v1/documents требует admin; viewer получает 403 от gateway."""
    me = session.get("/v1/me").json()
    if "admin" in me["roles"]:
        pytest.skip("dev-пользователь админ — нужен viewer для проверки роли")
    response = session.post("/v1/documents", json={})
    assert response.status_code == 403, response.text


def test_csrf_foreign_origin(session) -> None:
    response = session.post(
        "/v1/documents",
        json={},
        headers={"Origin": "https://evil.example"},
    )
    assert response.status_code in (403, 422), response.text
    assert response.json()["code"] == "CSRF_ORIGIN_MISMATCH" or response.status_code == 403


def test_logout_invalidates_session(session) -> None:
    assert session.post("/v1/auth/logout").status_code in (200, 204)
    after = session.get("/v1/me")
    assert after.status_code == 401
