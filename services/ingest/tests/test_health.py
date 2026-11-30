from pathlib import Path

import httpx
import pytest
import yaml

from app.config import Settings
from app.main import create_app


@pytest.mark.asyncio
async def test_openapi_operations_and_health():
    app = create_app(Settings(events_enabled=False))
    contract = yaml.safe_load((Path(__file__).resolve().parents[3] / 'contracts/openapi/ingest-service.yaml').read_text(encoding='utf-8-sig'))
    generated = app.openapi()
    for path, methods in contract['paths'].items():
        for method, operation in methods.items():
            if 'operationId' in operation:
                assert generated['paths'][path][method]['operationId'] == operation['operationId']
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        assert (await client.get('/healthz')).status_code == 200
        response = await client.get('/readyz')
        assert response.status_code == 503
        assert response.json()['code'] == 'NOT_READY'

@pytest.mark.asyncio
@pytest.mark.parametrize('method,path', [('GET','/v1/jobs'), ('POST','/v1/jobs'), ('GET','/v1/jobs/x'),
    ('POST','/v1/jobs/x:retry'), ('POST','/v1/jobs/x:cancel'), ('POST','/v1/reindex'), ('GET','/v1/stats')])
async def test_dev_auth_disabled(method, path):
    app = create_app(Settings(auth_dev_mode=False, events_enabled=False))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.request(method, path, headers={'X-Dev-User': 'u:admin:hr'})
    assert response.status_code == 401
    assert response.headers['content-type'].startswith('application/problem+json')

@pytest.mark.asyncio
async def test_nonadmin_forbidden():
    app = create_app(Settings(auth_dev_mode=True, events_enabled=False))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.get('/v1/jobs', headers={'X-Dev-User': 'u:reader:hr'})
    assert response.status_code == 403
