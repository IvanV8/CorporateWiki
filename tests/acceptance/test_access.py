"""Приёмка access: act-токены, матрица прав, ACL пространств, идемпотентность членства.

Критерии — docs/briefs/01-access.md. Тесты написаны по контракту, не по реализации.

Особенность сервиса: `/v1/authorize` и защищённые ресурсы требуют act-токен
(контракт объявляет `bearerAuth`), а не только dev-заголовок. Поэтому клиенты
получают токен через `/v1/tokens:act` и отправляют оба заголовка.
"""

import base64
import json
import os
import uuid

import httpx
import pytest

from conftest import ADMIN_ID, VIEWER_ID, dev_user

pytestmark = pytest.mark.access

ADMIN = dev_user(ADMIN_ID, ["admin"], ["hr", "finance"])
VIEWER = dev_user(VIEWER_ID, ["viewer"], ["hr"])


def _claims(token: str) -> dict:
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload))


def _seed(api, user_id: str, roles: list[str], spaces: list[str] | None = None) -> None:
    """Dev-seed из брифа: только ENV=dev, без аутентификации."""
    response = api().post(
        "/internal/dev/users",
        json={
            "id": user_id,
            "email": f"{user_id}@corp.local",
            "display_name": user_id,
            "roles": roles,
            "spaces": spaces or [],
        },
    )
    assert response.status_code in (201, 200, 409), response.text


def _make_space(admin, slug: str, acl_policy: str = "space_members") -> str:
    response = admin.post(
        "/v1/spaces",
        json={"slug": slug, "title": slug.upper(), "acl_policy": acl_policy},
    )
    assert response.status_code in (201, 409), response.text
    return slug


@pytest.fixture(autouse=True)
def seed_default_principals(api) -> None:
    """Сервис резолвит роли из каталога, поэтому пользователи должны существовать."""
    _seed(api, ADMIN_ID, ["admin"], ["hr", "finance"])
    _seed(api, VIEWER_ID, ["viewer"], ["hr"])
    yield


@pytest.fixture
def auth(api):
    """Клиент с act-токеном для dev-пользователя.

    Токен выпускается администратором (как это делает gateway) и **не кэшируется**:
    в claims зашит снимок `spaces`, поэтому после создания пространства нужен новый токен.
    """
    state: dict[str, str] = {}

    def _admin_token() -> str:
        if "admin" not in state:
            issued = api(ADMIN).post("/v1/tokens:act", json={"subject": ADMIN_ID})
            assert issued.status_code == 200, f"act-токен админа не выпущен: {issued.text}"
            state["admin"] = issued.json()["token"]
        return state["admin"]

    def _build(user_header: str) -> httpx.Client:
        subject = user_header.split(":")[0]
        if subject == ADMIN_ID:
            issued = api(ADMIN).post("/v1/tokens:act", json={"subject": subject})
        else:
            issued = api(ADMIN).post(
                "/v1/tokens:act",
                json={"subject": subject},
                headers={"X-Act-Token": _admin_token()},
            )
        assert issued.status_code == 200, f"act-токен не выпущен: {issued.status_code} {issued.text}"
        client = api(user_header)
        client.headers["X-Act-Token"] = issued.json()["token"]
        return client

    return _build


@pytest.fixture
def admin(auth):
    return auth(ADMIN)


@pytest.fixture
def viewer(auth):
    return auth(VIEWER)


def test_healthz_readyz(anon) -> None:
    assert anon.get("/healthz").status_code == 200
    assert anon.get("/readyz").status_code == 200


def test_seed_then_issue_act_token(auth) -> None:
    response = auth(ADMIN).post("/v1/tokens:act", json={"subject": VIEWER_ID})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["token_type"] == "Bearer"

    claims = _claims(body["token"])
    assert claims["sub"] == VIEWER_ID
    assert claims["aud"] == "consultant-internal"
    assert set(claims["roles"]) == {"viewer"}
    assert "hr" in claims["spaces"]
    assert 15 <= claims["exp"] - claims["iat"] <= 120
    assert claims["jti"]


def test_token_ttl_bounds(auth) -> None:
    admin = auth(ADMIN)
    for ttl in (15, 120):
        response = admin.post("/v1/tokens:act", json={"subject": VIEWER_ID, "ttl_seconds": ttl})
        assert response.status_code == 200, response.text
        claims = _claims(response.json()["token"])
        assert ttl - 1 <= claims["exp"] - claims["iat"] <= ttl + 1

    assert admin.post("/v1/tokens:act", json={"subject": VIEWER_ID, "ttl_seconds": 5}).status_code == 422


@pytest.mark.parametrize(
    ("role", "action", "expected"),
    [
        ("viewer", "document.read", True),
        ("viewer", "document.write", False),
        ("viewer", "document.delete", False),
        ("viewer", "chat.ask", True),
        ("viewer", "audit.read", False),
        ("editor", "document.read", True),
        ("editor", "document.write", True),
        ("editor", "document.delete", False),
        ("editor", "space.manage", False),
        ("admin", "document.read", True),
        ("admin", "document.delete", True),
        ("admin", "space.manage", True),
        ("admin", "audit.read", True),
        ("admin", "index.admin", True),
    ],
)
def test_authorize_matrix(api, auth, role: str, action: str, expected: bool) -> None:
    subject = f"matrix-{role}"
    _seed(api, subject, [role], ["hr"])
    response = auth(ADMIN).post(
        "/v1/authorize",
        json={
            "subject": subject,
            "action": action,
            "resource": {"type": "space", "space_id": "hr"},
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["allow"] is expected, f"{role} / {action}"


def test_viewer_cannot_create_space(auth) -> None:
    response = auth(VIEWER).post(
        "/v1/spaces",
        json={"slug": f"v-{uuid.uuid4().hex[:8]}", "title": "Nope", "acl_policy": "space_members"},
    )
    assert response.status_code == 403, response.text


def test_foreign_space_hidden(auth, api) -> None:
    admin = auth(ADMIN)
    finance = _make_space(admin, f"fin-{uuid.uuid4().hex[:6]}")

    listed = auth(VIEWER).get("/v1/spaces")
    assert listed.status_code == 200
    slugs = {item["slug"] for item in listed.json()["items"]}
    assert finance not in slugs

    direct = auth(VIEWER).get(f"/v1/spaces/{finance}")
    assert direct.status_code in (403, 404), "чужое пространство не должно быть доступно по id"


def test_all_employees_scope(auth) -> None:
    admin = auth(ADMIN)
    public_space = _make_space(admin, f"all-{uuid.uuid4().hex[:6]}", acl_policy="all_employees")

    response = admin.get(f"/internal/v1/principals/{VIEWER_ID}/scope")
    assert response.status_code == 200, response.text
    assert public_space in response.json()["spaces"]


def test_membership_bumps_policy_version(auth, api) -> None:
    admin = auth(ADMIN)
    space = _make_space(admin, f"ver-{uuid.uuid4().hex[:6]}")
    admin = auth(ADMIN)  # свежий токен: в claims уже есть новое пространство
    subject = f"member-{uuid.uuid4().hex[:6]}"
    _seed(api, subject, ["viewer"], [])

    before = admin.get(f"/internal/v1/principals/{subject}/scope").json()["spaces_version"]

    added = admin.put(f"/v1/spaces/{space}/members", json={"user_id": subject, "role": "viewer"})
    assert added.status_code == 200, added.text

    after = admin.get(f"/internal/v1/principals/{subject}/scope").json()["spaces_version"]
    assert after > before, "изменение членства обязано увеличивать policy_version"


def test_membership_idempotent(auth, api) -> None:
    admin = auth(ADMIN)
    space = _make_space(admin, f"idem-{uuid.uuid4().hex[:6]}")
    admin = auth(ADMIN)  # свежий токен: в claims уже есть новое пространство
    subject = f"idem-{uuid.uuid4().hex[:6]}"
    _seed(api, subject, ["viewer"], [])

    admin.put(f"/v1/spaces/{space}/members", json={"user_id": subject, "role": "viewer"})
    version_once = admin.get(f"/internal/v1/principals/{subject}/scope").json()["spaces_version"]

    second = admin.put(f"/v1/spaces/{space}/members", json={"user_id": subject, "role": "viewer"})
    assert second.status_code == 200
    version_twice = admin.get(f"/internal/v1/principals/{subject}/scope").json()["spaces_version"]
    assert version_twice == version_once, "повторное добавление не должно менять политику"


@pytest.mark.skipif(
    os.getenv("EXPECT_PROD") != "1",
    reason="запусти сервис с ENV=prod и EXPECT_PROD=1",
)
def test_dev_seed_disabled_in_prod(api) -> None:
    response = api().post(
        "/internal/dev/users",
        json={"id": "prod-user", "email": "p@corp.local", "display_name": "p", "roles": ["viewer"]},
    )
    assert response.status_code == 404, "dev-seed обязан отсутствовать вне dev"
