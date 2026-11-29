import re
from pathlib import Path

import pytest


@pytest.fixture
def contract_text():
    return (Path(__file__).resolve().parents[3] /
                "contracts/openapi/access-service.yaml").read_text(encoding="utf-8")


async def test_operation_inventory(client, contract_text):
    expected = set(re.findall(r"operationId:\s*(\S+)", contract_text))
    routes = client._transport.app.routes
    actual = {route.operation_id for route in routes if getattr(route, "operation_id", None)}
    assert actual == expected
    extras = {route.path for route in routes if not getattr(route, "operation_id", None)}
    assert extras == {"/openapi.json", "/metrics", "/internal/dev/users"}
