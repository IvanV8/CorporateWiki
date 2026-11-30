import asyncio
import copy
from datetime import timedelta

import structlog
from prometheus_client import Counter, Histogram
from sqlalchemy import select, text

from app.db.models import DeadLetter, DeletedDocument, Job, Stage, now
from app.domain.errors import PipelineError
from app.domain.jobs import STAGES, emit, identity, lock_number
from app.domain.parsing import chunk_markdown, parse_file

log = structlog.get_logger()
DLQ = Counter('ingest_dead_letters_total', 'Exhausted jobs and messages', ['direction'])
DURATION = Histogram('ingest_stage_duration_seconds', 'Stage duration', ['stage'])
STATUSES = ('parsing', 'parsing', 'chunking', 'embedding', 'indexing', 'swapping', 'swapping')
ERRORS = ('PARSE_FAILED', 'PARSE_FAILED', 'PARSE_FAILED', 'EMBEDDING_UNAVAILABLE', 'INDEX_WRITE_FAILED', 'SWAP_FAILED', 'INDEX_WRITE_FAILED')

class Pipeline:
    def __init__(self, settings, sessions, engine, clients, store, redis):
        self.settings, self.sessions, self.engine = settings, sessions, engine
        self.clients, self.store, self.redis = clients, store, redis

    async def once(self):
        # One session-level advisory lock serializes space generation assembly, swap and deletion.
        # It is automatically released on connection/process failure. Checkpoints survive it.
        async with self.engine.connect() as connection:
            acquired = await connection.scalar(text('SELECT pg_try_advisory_lock(:key)'), {'key': lock_number('ingest-pipeline')})
            await connection.commit()
            if not acquired:
                return False
            try:
                async with self.sessions() as session:
                    job = await session.scalar(select(Job).where(Job.status.in_(STATUSES + ('queued',)), Job.next_attempt_at <= now()).order_by(Job.priority, Job.created_at).limit(1))
                    job_id = job.id if job else None
                if job_id:
                    await self.run(job_id)
                    return True
                return False
            finally:
                await connection.execute(text('SELECT pg_advisory_unlock(:key)'), {'key': lock_number('ingest-pipeline')})
                await connection.commit()

    async def run(self, job_id):
        async with self.sessions() as s, s.begin():
            job = await s.get(Job, job_id)
            job.attempts += 1
            job.started_at = job.started_at or now()
        for index, name in enumerate(STAGES):
            async with self.sessions() as s, s.begin():
                job = await s.get(Job, job_id, with_for_update=True)
                stage = await s.get(Stage, (job_id, name))
                if stage.status == 'done':
                    continue
                if job.cancelled_at or await self.redis.get('ingest:cancel:' + job_id) or await s.get(DeletedDocument, job.document_id):
                    await self.fail(s, job, stage, 'CANCELLED', 'Job cancelled', terminal=True)
                    return
                job.status = STATUSES[index]
                stage.status, stage.started_at, stage.error = 'running', now(), None
            try:
                async with self.sessions() as s:
                    job = await s.get(Job, job_id)
                    checkpoint = copy.deepcopy(job.checkpoint)
                    started = now()
                    source = await self.execute(name, job, checkpoint, s)
                async with self.sessions() as s, s.begin():
                    job = await s.get(Job, job_id)
                    stage = await s.get(Stage, (job_id, name))
                    job.checkpoint = checkpoint
                    if source is not None:
                        job.source = source
                    stage.status, stage.finished_at = 'done', now()
                    stage.items_total = stage.items_done = len(checkpoint.get('chunks', [])) if index >= 2 else 1
                    job.chunks_total = len(checkpoint.get('chunks', []))
                    job.chunks_reused = checkpoint.get('reused', 0)
                    job.progress = int((index+1)*100/7)
                    DURATION.labels(name).observe((now()-started).total_seconds())
                    self.progress(s, job, stage)
                    if name == 'publish':
                        job.status, job.finished_at, job.error = 'done', now(), None
                        if job.mode != 'acl':
                            emit(s, job, 'ingest.completed.v1', {**identity(job), 'version_no': job.payload['version_no'],
                                 'space_id': job.space_id, 'namespace': job.namespace, 'alias': 'space-' + job.space_id,
                                 'chunk_count': job.chunks_total, 'reused_chunks': job.chunks_reused,
                                 'page_count': checkpoint['parsed']['page_count'],
                                 'duration_ms': (now()-job.started_at).total_seconds()*1000,
                                 'embedding_model': checkpoint['model'], 'chunking_version': 'structural-v1'})
            except Exception as exc:
                log.exception('pipeline_stage_failed', job_id=job_id, stage=name, trace_id=job.payload.get('correlation_id', job_id))
                async with self.sessions() as s, s.begin():
                    job = await s.get(Job, job_id)
                    stage = await s.get(Stage, (job_id, name))
                    await self.fail(s, job, stage, getattr(exc, 'code', ERRORS[index]),
                                    str(exc) if isinstance(exc, PipelineError) else 'Stage dependency failed')
                return

    def progress(self, session, job, stage):
        if job.mode == 'acl':
            return
        if job.progress - job.emitted_progress < 5 or (job.progress_at and (now()-job.progress_at).total_seconds() < 2):
            return
        job.emitted_progress, job.progress_at = job.progress, now()
        emit(session, job, 'ingest.stage.changed.v1', {**identity(job), 'stage': stage.name, 'status': stage.status,
             'progress': job.progress, 'items_total': stage.items_total, 'items_done': stage.items_done, 'namespace': job.namespace})

    async def fail(self, session, job, stage, code, message, terminal=False):
        job.error = {'code': code, 'message': message[:2000], 'retryable': code != 'CANCELLED'}
        stage.status, stage.error, stage.finished_at = 'failed', message[:2000], now()
        if terminal or job.attempts >= 5:
            job.status, job.finished_at = 'failed', now()
            emit(session, job, 'ingest.failed.v1', {**identity(job), 'version_no': job.payload['version_no'],
                 'stage': stage.name, 'error': job.error, 'attempts': max(1, job.attempts),
                 'partial': stage.name in ('write_index', 'swap', 'publish')})
            if code != 'CANCELLED':
                session.add(DeadLetter(job_id=job.id, event={'job_id': job.id, 'stage': stage.name}, error=message[:2000], attempts=job.attempts))
                DLQ.labels('job').inc()
        else:
            job.status = 'queued'
            job.next_attempt_at = now() + timedelta(seconds=2**job.attempts)

    async def execute(self, name, job, cp, session):
        if job.mode == 'acl':
            if name == 'write_index':
                await self.clients.reindex_acl(job.document_id, job.space_id, job.payload.get('acl', []))
            return None
        if name == 'fetch':
            return await self.store.fetch(job.payload)
        if name == 'parse':
            cp['parsed'] = await asyncio.to_thread(parse_file, job.source, job.payload['mime'])
        elif name == 'chunk':
            cp['chunks'] = chunk_markdown(cp['parsed']['markdown'], job.document_id, job.version_id, job.space_id,
                                          job.payload.get('title', 'Document'), job.payload.get('acl', []))
            for node in cp['parsed']['toc']:
                offset = int(node['anchor'].removeprefix('#heading-'))
                containing = next((c for c in cp['chunks'] if c['char_start'] <= offset < c['char_end']), None)
                if containing:
                    node['anchor'] = containing['anchor']
        elif name == 'embed':
            cp['model'] = job.payload.get('embedding_model') or self.settings.embedding_model
            cp['reused'] = await self.clients.embed(cp['chunks'], cp['model'], job.space_id)
        elif name == 'write_index':
            # Persisted derived checkpoints are ingest-owned build artifacts, not foreign DB reads.
            previous = await session.scalars(select(Job).where(Job.space_id == job.space_id, Job.status == 'done', Job.mode != 'acl').order_by(Job.created_at.desc()))
            seen, chunks = {job.document_id}, list(cp['chunks'])
            deleted = set(await session.scalars(select(DeletedDocument.id)))
            for old in previous:
                if old.document_id not in seen and old.document_id not in deleted:
                    seen.add(old.document_id)
                    old_chunks = copy.deepcopy(old.checkpoint.get('chunks', []))
                    if old.checkpoint.get('model') != cp['model']:
                        await self.clients.embed(old_chunks, cp['model'], job.space_id)
                    chunks.extend(old_chunks)
            generation = job.namespace[len(job.space_id)+1:]
            # A replay may encounter an existing staging namespace; verify identity before reuse.
            namespaces = await self.clients.namespaces(job.space_id)
            exists = any(n['namespace'] == job.namespace and n['space_id'] == job.space_id for n in namespaces)
            if not exists:
                await self.clients.create_namespace(job.space_id, generation)
            batch, size = [], 0
            import json
            for chunk in chunks:
                length = len(json.dumps(chunk).encode())
                if batch and (len(batch) == 500 or size + length > 7_500_000):
                    await self.upsert(job, batch, cp['model'])
                    batch, size = [], 0
                batch.append(chunk)
                size += length
            if batch:
                await self.upsert(job, batch, cp['model'])
        elif name == 'swap':
            # Content is saved before making the new generation visible; publish retries are harmless.
            await self.clients.content(job, cp['parsed'], cp['chunks'])
            alias = 'space-' + job.space_id
            namespaces = await self.clients.namespaces(job.space_id, alias=alias)
            already_active = any(n['namespace'] == job.namespace and n['status'] == 'active' for n in namespaces)
            if not already_active:
                await self.clients.swap(job.namespace, job.space_id, alias)
        elif name == 'publish':
            await self.clients.content(job, cp['parsed'], cp['chunks'])
        return None

    async def upsert(self, job, chunks, model):
        await self.clients.upsert(job.namespace, job.space_id, chunks, model)

    async def loop(self):
        while True:
            try:
                worked = await self.once()
            except Exception:
                log.exception('pipeline_worker_failed', trace_id='worker')
                worked = False
            if not worked:
                await asyncio.sleep(.5)
