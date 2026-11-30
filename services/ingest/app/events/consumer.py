from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.db.models import ConsumedEvent, DeletedDocument, Job, now
from app.domain.errors import Problem
from app.domain.jobs import ACTIVE, create_job, lock


async def consume(session, event, clients=None, redis=None):
    if event.get('specversion') != '1.0' or not isinstance(event.get('data'), dict):
        raise ValueError('Invalid CloudEvent')
    kind, data = event['type'], event['data']
    if kind not in {'documents.version.created.v1', 'documents.deleted.v1'}:
        raise ValueError('Unsupported event type')
    inserted = await session.scalar(insert(ConsumedEvent).values(event_id=event['id']).on_conflict_do_nothing().returning(ConsumedEvent.event_id))
    if not inserted:
        return False
    if kind == 'documents.version.created.v1':
        required = ('document_id', 'version_id', 'version_no', 'space_id', 'mime', 'size_bytes', 'sha256')
        if any(k not in data for k in required):
            raise ValueError('Incomplete source event')
        if await session.get(DeletedDocument, data['document_id']):
            return True
        try:
            # Different event IDs for the same active version must also be harmless.
            async with session.begin_nested():
                await create_job(session, data)
        except Problem as exc:
            if exc.code != 'JOB_ALREADY_RUNNING':
                raise
    else:
        # Signal the running worker before waiting for its lock. Do not lock job rows
        # until it has stopped: otherwise worker and consumer could deadlock.
        if redis:
            active_ids = await session.scalars(select(Job.id).where(Job.document_id == data['document_id'], Job.status.in_(ACTIVE)))
            for job_id in active_ids:
                await redis.set('ingest:cancel:' + job_id, '1')
        await lock(session, 'ingest-pipeline')
        await session.execute(insert(DeletedDocument).values(id=data['document_id']).on_conflict_do_nothing())
        jobs = await session.scalars(select(Job).where(Job.document_id == data['document_id'], Job.status.in_(ACTIVE)).with_for_update())
        for job in jobs:
            job.cancelled_at = now()
            if redis:
                await redis.set('ingest:cancel:' + job.id, '1')
        if clients:
            await clients.delete_document(data['document_id'], data['space_id'])
    return True
