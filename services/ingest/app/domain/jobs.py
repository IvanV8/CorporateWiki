import hashlib

from sqlalchemy import select, text

from app.db.models import DeletedDocument, Job, Outbox, Stage, new_id, now
from app.domain.errors import Problem

STAGES = ('fetch', 'parse', 'chunk', 'embed', 'write_index', 'swap', 'publish')
ACTIVE = ('queued', 'parsing', 'chunking', 'embedding', 'indexing', 'swapping')

def lock_number(value):
    return int.from_bytes(hashlib.sha256(value.encode()).digest()[:8], 'big', signed=True)

async def lock(session, key):
    await session.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': lock_number(key)})

async def create_job(session, payload, mode=None, priority=None):
    await lock(session, 'version:' + payload['version_id'])
    if await session.get(DeletedDocument, payload['document_id']):
        raise Problem(404, 'DOCUMENT_NOT_FOUND')
    existing = await session.scalar(select(Job).where(Job.version_id == payload['version_id'], Job.status.in_(ACTIVE)))
    if existing:
        raise Problem(409, 'JOB_ALREADY_RUNNING')
    timestamp = now()
    generation = timestamp.strftime('%Y%m%dT%H%M%S%fZ')
    job = Job(id=new_id(), document_id=payload['document_id'], version_id=payload['version_id'],
              space_id=payload['space_id'], mode=mode or payload['mode'],
              priority=priority if priority is not None else (3 if payload['mode'] == 'update' else payload.get('priority', 5)),
              namespace=payload['space_id'] + '-' + generation, payload=payload)
    session.add(job)
    await session.flush()
    for name in STAGES:
        session.add(Stage(job_id=job.id, name=name))
    await session.flush()
    return job

async def serialize(session, job):
    result = {k: getattr(job, k) for k in ('id', 'document_id', 'version_id', 'space_id', 'mode', 'status', 'progress', 'attempts', 'priority', 'chunks_total', 'chunks_reused', 'namespace')}
    for key in ('created_at', 'started_at', 'finished_at'):
        value = getattr(job, key)
        if value:
            result[key] = value.isoformat()
    if job.error:
        result['error'] = job.error['code'] + ': ' + job.error['message']
    stages = {s.name: s for s in await session.scalars(select(Stage).where(Stage.job_id == job.id))}
    result['stages'] = []
    for name in STAGES:
        s = stages[name]
        row = {'name': name, 'status': s.status, 'items_total': s.items_total, 'items_done': s.items_done}
        for key in ('started_at', 'finished_at'):
            if getattr(s, key):
                row[key] = getattr(s, key).isoformat()
        if s.started_at and s.finished_at:
            row['duration_ms'] = (s.finished_at - s.started_at).total_seconds()*1000
        if s.error:
            row['error'] = s.error
        result['stages'].append(row)
    return result

def emit(session, job, kind, data):
    timestamp = now().isoformat()
    data = {**data, 'occurred_at': timestamp, 'actor': job.payload.get('actor', {'type': 'service', 'id': 'ingest'}),
            'correlation_id': job.payload.get('correlation_id', job.id)}
    event_id = new_id()
    session.add(Outbox(id=event_id, event={'specversion': '1.0', 'id': event_id, 'source': 'ingest',
                              'type': kind,
                              'time': timestamp, 'datacontenttype': 'application/json',
                              'correlationid': data['correlation_id'], 'data': data}))

def identity(job):
    return {'job_id': job.id, 'document_id': job.document_id, 'version_id': job.version_id}
