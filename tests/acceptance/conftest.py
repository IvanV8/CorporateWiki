"""Общие фикстуры приёмочных тестов.

Тесты чёрного ящика: обращаются к сервису по HTTP, не импортируют его код.
Если сервис не поднят — все тесты скипаются (чтобы отличать «не готово» от «сломано»).
"""

import json
import os
import time

import httpx
import pytest

BASE_URL = os.getenv("BASE_URL", "http://localhost:8081")
TIMEOUT = float(os.getenv("ACCEPTANCE_TIMEOUT", "20"))


def dev_user(user_id: str, roles: list[str], spaces: list[str]) -> str:
    """Формат X-Dev-User из AGENTS.md §5: <id>:<role1,role2>:<space1,space2>."""
    return f"{user_id}:{','.join(roles)}:{','.join(spaces)}"


ADMIN_ID = "acc-admin"
VIEWER_ID = "acc-viewer"

ADMIN = os.getenv("DEV_ADMIN", dev_user(ADMIN_ID, ["admin"], ["hr", "finance"]))
VIEWER = os.getenv("DEV_VIEWER", dev_user(VIEWER_ID, ["viewer"], ["hr"]))


def mint_act_token(
    subject: str = ADMIN_ID,
    roles: tuple[str, ...] = ("admin",),
    spaces: tuple[str, ...] = ("hr", "finance"),
    actor_type: str | None = None,
) -> str | None:
    """Подписывает act-токен dev-ключом (deploy/dev-keys) для внутренних эндпоинтов.

    В проде токен выпускает только access; здесь — тестовая эмуляция, чтобы проверять
    `/internal/**` без поднятого access. Требует `ACT_PRIVATE_KEYS` в окружении.
    """
    raw = os.getenv("ACT_PRIVATE_KEYS")
    if not raw:
        return None
    private_pem = json.loads(raw)["dev-1"]
    kid = os.getenv("ACT_SIGNING_KID", "dev-1")
    now = int(time.time())
    payload = {
        "iss": "access",
        "aud": os.getenv("ACT_AUDIENCE", "consultant-internal"),
        "sub": subject,
        "roles": list(roles),
        "spaces": list(spaces),
        "sid": "acceptance",
        "jti": f"acc-{now}",
        "iat": now,
        "exp": now + 60,
    }
    if actor_type:
        payload["actor_type"] = actor_type
    import jwt  # локальный импорт: нужен только тестам внутренних эндпоинтов

    return jwt.encode(payload, private_pem, algorithm="EdDSA", headers={"kid": kid})


@pytest.fixture(scope="session", autouse=True)
def require_service() -> None:
    try:
        response = httpx.get(f"{BASE_URL}/healthz", timeout=3.0)
    except Exception:  # noqa: BLE001 — любая сетевая ошибка означает «не запущен»
        pytest.skip(f"сервис недоступен по {BASE_URL} — сначала подними его")
    if response.status_code != 200:
        pytest.skip(f"/healthz вернул {response.status_code}")


@pytest.fixture
def api():
    clients: list[httpx.Client] = []

    def _make(dev_user_header: str | None = None) -> httpx.Client:
        headers = {"X-Dev-User": dev_user_header} if dev_user_header else {}
        client = httpx.Client(base_url=BASE_URL, headers=headers, timeout=TIMEOUT)
        clients.append(client)
        return client

    yield _make
    for client in clients:
        client.close()


@pytest.fixture
def admin(api):
    return api(ADMIN)


@pytest.fixture
def viewer(api):
    return api(VIEWER)


@pytest.fixture
def anon(api):
    return api(None)
