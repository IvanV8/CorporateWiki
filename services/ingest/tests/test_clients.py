import asyncio

import httpx
import pytest

from app.clients.services import ServiceClients
from app.config import Settings


@pytest.mark.asyncio
async def test_embedding_batches_concurrency_and_cached():
    active = maximum = 0
    sizes = []
    async def handler(request):
        import json
        nonlocal active, maximum
        body = json.loads(request.content)
        sizes.append(len(body['input']))
        active += 1
        maximum = max(maximum, active)
        await asyncio.sleep(.001)
        active -= 1
        return httpx.Response(200, json={'data': [{'index': i, 'embedding': [0.0]*1024, 'cached': True} for i in range(len(body['input']))]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        clients = ServiceClients(Settings(embed_concurrency=2), http)
        chunks = [{'text': 'policy'} for _ in range(100)]
        reused = await clients.embed(chunks, 'bge-m3', 'hr')
    assert reused == 100
    assert max(sizes) <= 32
    assert maximum == 2
    assert all(len(c['embedding']) == 1024 for c in chunks)
