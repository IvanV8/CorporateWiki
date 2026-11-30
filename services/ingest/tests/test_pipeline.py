import hashlib
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import jsonschema
import pytest
from sqlalchemy import func, select

from app.clients.services import ServiceClients
from app.config import Settings
from app.db.models import DeadLetter, Job, Outbox, Stage, now
from app.domain.jobs import STAGES, create_job
from app.domain.pipeline import Pipeline
from app.events.consumer import consume
from app.main import create_app


class FakeRedis:
    def __init__(self):
        self.values = {}
    async def set(self, key, value):
        self.values[key] = value
    async def get(self, key):
        return self.values.get(key)
    async def delete(self, key):
        self.values.pop(key, None)


class FakeClients:
    namespaces = ServiceClients.namespaces
    create_namespace = ServiceClients.create_namespace
    upsert = ServiceClients.upsert
    swap = ServiceClients.swap
    reindex_acl = ServiceClients.reindex_acl
    def __init__(self):
        self.calls = []
        self.embed_count = 0
        self.content_count = 0
        self.namespaces = []
    async def request(self, target, method, path, space, body=None):
        self.calls.append((path, body))
        if method == 'GET':
            return {'items': self.namespaces}
        if path == '/v1/index/namespaces':
            self.namespaces.append({'namespace': space + '-' + body['generation'], 'space_id': space, 'status': 'building'})
        return {}
    async def content(self, job, parsed, chunks):
        self.content_count += 1
    async def embed(self, chunks, model, space):
        self.embed_count += 1
        for chunk in chunks:
            chunk['embedding'] = [0.0]*1024
        return len(chunks)
    async def delete_document(self, document_id, space):
        self.calls.append(('delete', document_id))


def payload():
    content = b'## Leave policy\n' + b'Annual leave needs approval. ' * 150
    return content, {'document_id': 'd1', 'version_id': 'v1', 'version_no': 1, 'space_id': 'hr',
        'mode': 'create', 'mime': 'text/markdown', 'size_bytes': len(content), 'sha256': hashlib.sha256(content).hexdigest(),
        'source_uri': 's3://docs/d1/v1/policy.md', 'actor': {'type':'user','id':'lead'},
        'correlation_id': 'trace1', 'occurred_at': now().isoformat(), 'doc_type': 'policy'}


async def setup_pipeline(database):
    engine, sessions = database
    data, event = payload()
    clients, redis, store = FakeClients(), FakeRedis(), SimpleNamespace(fetch=AsyncMock(return_value=data))
    async with sessions() as session, session.begin():
        job = await create_job(session, event)
        job_id = job.id
    pipeline = Pipeline(Settings(), sessions, engine, clients, store, redis)
    return pipeline, job_id, clients, redis, store


@pytest.mark.asyncio
async def test_duplicate_delivery_and_transactional_completion(database):
    engine, sessions = database
    data, event = payload()
    envelope = {'id':'event-1', 'specversion':'1.0', 'type':'documents.version.created.v1', 'data':event}
    async with sessions() as s, s.begin():
        assert await consume(s, envelope)
    async with sessions() as s, s.begin():
        assert not await consume(s, envelope)
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(Job)) == 1
    clients = FakeClients()
    pipeline = Pipeline(Settings(), sessions, engine, clients, SimpleNamespace(fetch=AsyncMock(return_value=data)), FakeRedis())
    assert await pipeline.once()
    assert not await pipeline.once()
    async with sessions() as s:
        job = await s.scalar(select(Job))
        assert job.status == 'done' and job.progress == 100
        assert {stage.name for stage in await s.scalars(select(Stage).where(Stage.status == 'done'))} == set(STAGES)
        events = [row.event for row in await s.scalars(select(Outbox))]
        assert len([e for e in events if e['type'] == 'ingest.completed.v1']) == 1
        assert job.chunks_reused > 0
        for envelope in events:
            assert 'markdown' not in envelope['data']
            schema_path = Path(__file__).resolve().parents[3] / 'contracts/schemas' / (envelope['type'] + '.json')
            jsonschema.validate(envelope['data'], json.loads(schema_path.read_text(encoding='utf-8-sig')))
        assert any(path.endswith('chunks:batchUpsert') for path, body in clients.calls)
        assert clients.content_count == 2


@pytest.mark.asyncio
async def test_five_parse_failures_and_resume(database):
    pipeline, job_id, _clients, redis, store = await setup_pipeline(database)
    store.fetch.return_value = b'bad utf8: \xff'
    _, sessions = database
    for _ in range(5):
        assert await pipeline.once()
        async with sessions() as s, s.begin():
            job = await s.get(Job, job_id)
            job.next_attempt_at = now() - timedelta(seconds=1)
    async with sessions() as s:
        job = await s.get(Job, job_id)
        assert job.status == 'failed' and job.error['code'] == 'PARSE_FAILED'
        assert await s.scalar(select(func.count()).select_from(DeadLetter)) == 1
        assert (await s.get(Stage, (job_id, 'fetch'))).status == 'done'
    assert store.fetch.await_count == 1
    app = create_app(Settings(auth_dev_mode=True, events_enabled=False))
    app.state.sessions, app.state.redis = sessions, redis
    async with sessions() as s, s.begin():
        job = await s.get(Job, job_id)
        job.source = b'## Repaired policy\nAnnual leave.'
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.post('/v1/jobs/' + job_id + ':retry', headers={'X-Dev-User':'u:admin:hr'})
        assert response.status_code == 202
    await pipeline.once()
    assert store.fetch.await_count == 1
    async with sessions() as s:
        assert (await s.get(Job, job_id)).status == 'done'


@pytest.mark.asyncio
async def test_cancel_does_not_swap(database):
    pipeline, job_id, clients, redis, store = await setup_pipeline(database)
    await redis.set('ingest:cancel:' + job_id, '1')
    await pipeline.once()
    _, sessions = database
    async with sessions() as s:
        job = await s.get(Job, job_id)
        assert job.status == 'failed' and job.error['code'] == 'CANCELLED'
        event = await s.scalar(select(Outbox))
        assert event.event['type'] == 'ingest.failed.v1'
    assert not clients.calls
    store.fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_acl_never_embeds(database):
    pipeline, job_id, clients, _redis, _store = await setup_pipeline(database)
    _, sessions = database
    async with sessions() as s, s.begin():
        (await s.get(Job, job_id)).mode = 'acl'
    await pipeline.once()
    assert clients.embed_count == 0
    assert [path for path, body in clients.calls] == ['/v1/index/reindex-hint']


@pytest.mark.asyncio
async def test_sql_acl_direct_id_and_list(database):
    _, sessions = database
    async with sessions() as s, s.begin():
        _, event = payload()
        job = await create_job(s, event)
        job_id = job.id
    app = create_app(Settings(auth_dev_mode=True, events_enabled=False))
    app.state.sessions = sessions
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test', headers={'X-Dev-User':'u:admin:other'}) as client:
        assert (await client.get('/v1/jobs')).json()['items'] == []
        assert (await client.get('/v1/jobs/' + job_id)).status_code == 404


@pytest.mark.asyncio
async def test_repeated_version_keeps_chunk_ids(database):
    pipeline, job_id, _clients, _redis, _store = await setup_pipeline(database)
    await pipeline.once()
    _, sessions = database
    async with sessions() as session, session.begin():
        first = await session.get(Job, job_id)
        first_ids = [c['chunk_id'] for c in first.checkpoint['chunks']]
        second = await create_job(session, {**first.payload, 'mode': 'reindex'})
        second_id = second.id
    await pipeline.once()
    async with sessions() as session:
        second = await session.get(Job, second_id)
        assert second.status == 'done'
        assert [c['chunk_id'] for c in second.checkpoint['chunks']] == first_ids
        assert second.chunks_reused == len(first_ids)


@pytest.mark.asyncio
async def test_deletion_is_deduplicated_and_prevents_recreation(database):
    pipeline, job_id, clients, redis, _store = await setup_pipeline(database)
    _, sessions = database
    deletion = {'id': 'delete-1', 'specversion': '1.0', 'type': 'documents.deleted.v1',
                'data': {'document_id': 'd1', 'space_id': 'hr'}}
    async with sessions() as session, session.begin():
        assert await consume(session, deletion, clients, redis)
    async with sessions() as session, session.begin():
        assert not await consume(session, deletion, clients, redis)
    await pipeline.once()
    assert [path for path, body in clients.calls] == ['delete']
    async with sessions() as session, session.begin():
        assert (await session.get(Job, job_id)).error['code'] == 'CANCELLED'
        _, event = payload()
        await consume(session, {'id': 'late-create', 'specversion': '1.0',
            'type': 'documents.version.created.v1', 'data': event})
        assert await session.scalar(select(func.count()).select_from(Job)) == 1
