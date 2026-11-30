import hashlib
import json
from datetime import timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select

from app.api.auth import authenticate, require_admin
from app.db.models import DeadLetter, Idempotency, Job, Stage, now
from app.domain.errors import Problem
from app.domain.jobs import ACTIVE, create_job, lock, serialize

router = APIRouter()
authenticate_dependency = Depends(authenticate)
idempotency_header = Header(alias='Idempotency-Key')
JobStatus = Literal['queued', 'parsing', 'chunking', 'embedding', 'indexing', 'swapping', 'done', 'failed', 'cancelled']

class CreateJobRequest(BaseModel):
    document_id: str
    version_id: str
    space_id: str | None = None
    mode: Literal['create', 'update', 'reindex', 'acl']
    priority: int = Field(default=5, ge=0, le=9)
    force: bool = False

class ReindexRequest(BaseModel):
    mode: Literal['full', 'acl', 'embeddings']
    space_id: str | None = None
    document_ids: list[str] | None = Field(default=None, max_length=1000)
    embedding_model: str | None = None
    priority: int = Field(default=8, ge=0, le=9)

async def admin(user=authenticate_dependency):
    require_admin(user)
    return user

admin_dependency = Depends(admin)

def scoped(user):
    return select(Job).where(Job.space_id.in_(user.spaces))

async def find(session, user, job_id, for_update=False):
    query = scoped(user).where(Job.id == job_id)
    if for_update:
        query = query.with_for_update()
    job = await session.scalar(query)
    if not job:
        raise Problem(404, 'JOB_NOT_FOUND')
    return job

async def replay(session, user, key, path, body):
    storage_key = user.id + ':' + path + ':' + str(key)
    fingerprint = hashlib.sha256(json.dumps({'body': body, 'spaces': sorted(user.spaces)}, sort_keys=True).encode()).hexdigest()
    await lock(session, storage_key)
    row = await session.get(Idempotency, storage_key)
    if row and row.fingerprint != fingerprint:
        raise Problem(409, 'IDEMPOTENCY_CONFLICT')
    return storage_key, fingerprint, row.response if row else None

@router.get('/v1/jobs', operation_id='ingest.listJobs')
async def list_jobs(request: Request, document_id: str | None = None, status: JobStatus | None = None,
                    cursor: str | None = None, limit: int = Query(20, ge=1, le=100), user=admin_dependency):
    async with request.app.state.sessions() as session:
        query = scoped(user)
        if document_id is not None:
            query = query.where(Job.document_id == document_id)
        if status is not None:
            query = query.where(Job.status == status)
        if cursor:
            last = await find(session, user, cursor)
            query = query.where((Job.created_at < last.created_at) | ((Job.created_at == last.created_at) & (Job.id < last.id)))
        rows = list(await session.scalars(query.order_by(Job.created_at.desc(), Job.id.desc()).limit(limit+1)))
        result = {'items': [await serialize(session, j) for j in rows[:limit]]}
        if len(rows) > limit:
            result['next_cursor'] = rows[limit-1].id
        return result

@router.post('/v1/jobs', status_code=202, operation_id='ingest.createJob')
async def post_job(body: CreateJobRequest, request: Request, idempotency_key: UUID = idempotency_header, user=admin_dependency):
    async with request.app.state.sessions() as session, session.begin():
        key, fingerprint, response = await replay(session, user, idempotency_key, 'jobs', body.model_dump())
        if response is not None:
            # Recheck scope even for an idempotency replay.
            await find(session, user, response['id'])
            return response
        previous = await session.scalar(scoped(user).where(Job.document_id == body.document_id, Job.version_id == body.version_id).order_by(Job.created_at.desc()).limit(1))
        if not previous:
            raise Problem(404, 'VERSION_NOT_FOUND', 'No source event for this version has been received')
        payload = {**previous.payload, 'mode': body.mode, 'actor': {'type': 'user', 'id': user.id}}
        if body.space_id is not None and body.space_id != previous.space_id:
            raise Problem(403, 'SPACE_FORBIDDEN')
        job = await create_job(session, payload, mode=body.mode, priority=body.priority)
        response = await serialize(session, job)
        session.add(Idempotency(key=key, fingerprint=fingerprint, response=response))
        return response

@router.get('/v1/jobs/{jobId}', operation_id='ingest.getJob')
async def get_job(jobId: str, request: Request, user=admin_dependency):
    async with request.app.state.sessions() as session:
        return await serialize(session, await find(session, user, jobId))

@router.post('/v1/jobs/{jobId}:retry', status_code=202, operation_id='ingest.retryJob')
async def retry(jobId: str, request: Request, user=admin_dependency):
    async with request.app.state.sessions() as session, session.begin():
        job = await find(session, user, jobId, True)
        if job.status != 'failed':
            raise Problem(409, 'JOB_NOT_FAILED')
        await lock(session, 'version:' + job.version_id)
        if await session.scalar(select(Job.id).where(Job.version_id == job.version_id, Job.status.in_(ACTIVE))):
            raise Problem(409, 'JOB_ALREADY_RUNNING')
        from app.db.models import DeletedDocument
        if await session.get(DeletedDocument, job.document_id):
            raise Problem(409, 'DOCUMENT_DELETED')
        await request.app.state.redis.delete('ingest:cancel:' + jobId)
        job.status, job.attempts, job.error = 'queued', 0, None
        job.cancelled_at, job.finished_at, job.next_attempt_at = None, None, now()
        await session.execute(delete(DeadLetter).where(DeadLetter.job_id == jobId))
        return await serialize(session, job)

@router.post('/v1/jobs/{jobId}:cancel', status_code=202, operation_id='ingest.cancelJob')
async def cancel(jobId: str, request: Request, user=admin_dependency):
    async with request.app.state.sessions() as session, session.begin():
        job = await find(session, user, jobId, True)
        if job.status not in ACTIVE or job.status == 'swapping':
            raise Problem(409, 'JOB_NOT_CANCELLABLE')
        await request.app.state.redis.set('ingest:cancel:' + jobId, '1')
        job.cancelled_at = now()
    return Response(status_code=202)

@router.post('/v1/reindex', status_code=202, operation_id='ingest.reindex')
async def reindex(body: ReindexRequest, request: Request, idempotency_key: UUID = idempotency_header, user=admin_dependency):
    if body.space_id is not None and body.space_id not in user.spaces:
        raise Problem(403, 'SPACE_FORBIDDEN')
    async with request.app.state.sessions() as session, session.begin():
        key, fingerprint, response = await replay(session, user, idempotency_key, 'reindex', body.model_dump())
        if response is not None:
            return response
        query = scoped(user)
        if body.space_id is not None:
            query = query.where(Job.space_id == body.space_id)
        if body.document_ids is not None:
            query = query.where(Job.document_id.in_(body.document_ids))
        rows = list(await session.scalars(query.order_by(Job.created_at.desc())))
        latest = {}
        for job in rows:
            latest.setdefault(job.document_id, job)
        if body.document_ids and set(body.document_ids) - set(latest):
            raise Problem(404, 'DOCUMENT_NOT_FOUND')
        count = 0
        from app.db.models import DeletedDocument, new_id
        for job in latest.values():
            if await session.get(DeletedDocument, job.document_id):
                continue
            payload = {**job.payload, 'mode': 'reindex', 'actor': {'type': 'user', 'id': user.id}}
            if body.embedding_model:
                payload['embedding_model'] = body.embedding_model
            await create_job(session, payload, mode='acl' if body.mode == 'acl' else 'reindex', priority=body.priority)
            count += 1
        response = {'batch_id': new_id(), 'documents_queued': count, 'mode': body.mode}
        session.add(Idempotency(key=key, fingerprint=fingerprint, response=response))
        return response

@router.get('/v1/stats', operation_id='ingest.getStats')
async def stats(request: Request, user=admin_dependency):
    async with request.app.state.sessions() as session:
        scope = Job.space_id.in_(user.spaces)
        counts = dict((await session.execute(select(Job.status, func.count()).where(scope).group_by(Job.status))).all())
        result = {'queued': counts.get('queued', 0), 'running': sum(counts.get(k, 0) for k in ACTIVE if k != 'queued'),
                  'workers': int(request.app.state.settings.events_enabled),
                  'failed_last_24h': await session.scalar(select(func.count()).select_from(Job).where(scope, Job.status == 'failed', Job.finished_at >= now()-timedelta(days=1))),
                  'dlq_size': await session.scalar(select(func.count()).select_from(DeadLetter).join(Job, Job.id == DeadLetter.job_id).where(scope))}
        oldest = await session.scalar(select(func.min(Job.created_at)).where(scope, Job.status == 'queued'))
        if oldest:
            result['oldest_queued_at'] = oldest.isoformat()
        for name, field in [('parse', 'avg_parse_ms'), ('embed', 'avg_embed_ms_per_chunk')]:
            duration = func.extract('epoch', Stage.finished_at - Stage.started_at)*1000
            if name == 'embed':
                duration = duration / func.nullif(Stage.items_done, 0)
            value = await session.scalar(select(func.avg(duration)).join(Job, Job.id == Stage.job_id).where(scope, Stage.name == name, Stage.status == 'done'))
            if value is not None:
                result[field] = float(value)
        return result
