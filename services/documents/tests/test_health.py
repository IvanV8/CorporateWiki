from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def test_health_and_operation_ids():
    app = create_app(Settings(events_enabled=False))
    # No lifespan: this check must not connect to PostgreSQL, NATS or S3.
    client = TestClient(app)
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.text == "ok"
    assert response.headers["content-type"].startswith("text/plain")
    from conftest import CONTRACT

    expected = {
        operation["operationId"]
        for path in CONTRACT["paths"].values()
        for method, operation in path.items()
        if method in {"get", "post", "patch", "delete"}
    }
    actual = {
        operation["operationId"]
        for path in app.openapi()["paths"].values()
        for operation in path.values()
        if isinstance(operation, dict) and "operationId" in operation
    }
    assert actual == expected
    assert not any(path.startswith("/internal/") for path in app.openapi()["paths"])
    assert client.get("/metrics").status_code == 200


def test_dev_identity_disabled():
    app = create_app(Settings(auth_dev_mode=False, events_enabled=False))
    # Authentication fails before any request to the data store.
    client = TestClient(app)
    response = client.get("/v1/spaces", headers={"X-Dev-User": "admin:admin:hr"})
    assert response.status_code == 401
    assert response.headers["content-type"].startswith("application/problem+json")
