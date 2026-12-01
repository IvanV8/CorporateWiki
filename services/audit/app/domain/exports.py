import asyncio
import csv
import io
import json
import tempfile
from datetime import datetime

import boto3
import structlog
from botocore.config import Config
from sqlalchemy import select, update

from app.api.auth import Principal
from app.db.models import export_jobs, now
from app.db.repository import public, query

log = structlog.get_logger()
FIELDS = [
    "event_id",
    "occurred_at",
    "source",
    "action",
    "entity_type",
    "entity_id",
    "actor",
    "outcome",
    "request_id",
    "trace_id",
    "ip",
    "user_agent",
    "correlation_id",
    "details",
]


def csv_line(values):
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    cells = []
    for value in values:
        if isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False, default=str)
        elif isinstance(value, datetime):
            value = value.isoformat()
        value = "" if value is None else str(value)
        # CSV exports are often opened by spreadsheet applications.
        if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")):
            value = "'" + value
        cells.append(value)
    writer.writerow(cells)
    return buffer.getvalue()


async def csv_stream(sessions, statement):
    yield csv_line(FIELDS)
    async with sessions() as session, session.begin():
        result = await session.stream(statement.execution_options(yield_per=500))
        try:
            async for row in result.mappings():
                event = public(row)
                yield csv_line([event.get(field) for field in FIELDS])
        finally:
            await result.close()


class ExportWorker:
    def __init__(self, settings, sessions):
        self.settings, self.sessions = settings, sessions
        self.task = None

    def client(self):
        if not self.settings.s3_endpoint_url:
            raise ValueError("Configure the internal S3 endpoint before processing exports")
        return boto3.client(
            "s3",
            endpoint_url=self.settings.s3_endpoint_url,
            region_name=self.settings.s3_region,
            config=Config(connect_timeout=3, read_timeout=15, retries={"max_attempts": 2}),
        )

    def url(self, key):
        return self.client().generate_presigned_url(
            "get_object", Params={"Bucket": self.settings.s3_bucket, "Key": key}, ExpiresIn=3600
        )

    def upload(self, path, key):
        self.client().upload_file(
            path, self.settings.s3_bucket, key, ExtraArgs={"ContentType": "text/csv; charset=utf-8"}
        )

    async def once(self):
        async with self.sessions() as session, session.begin():
            # Keep the row lock until publication. A crashed worker rolls back and the job is reclaimable.
            row = (
                (
                    await session.execute(
                        select(export_jobs)
                        .where(export_jobs.c.status == "queued")
                        .order_by(export_jobs.c.created_at)
                        .with_for_update(skip_locked=True)
                        .limit(1)
                    )
                )
                .mappings()
                .first()
            )
            if not row:
                return
            filters = dict(row["filters"])
            principal = Principal("export", ["admin"], filters.pop("spaces"))
            for key in ("from", "to"):
                filters[key] = datetime.fromisoformat(filters[key])
            # NamedTemporaryFile is closed before upload so Windows can reopen it.
            with tempfile.TemporaryDirectory(prefix="audit-export-") as directory:
                path = directory + "/events.csv"
                count = 0
                with await asyncio.to_thread(open, path, "w", encoding="utf-8", newline="") as output:
                    async for chunk in csv_stream(self.sessions, query(principal, filters)):
                        await asyncio.to_thread(output.write, chunk)
                        count += 1
                await asyncio.to_thread(self.upload, path, row["file_key"])
            await session.execute(
                update(export_jobs)
                .where(export_jobs.c.id == row["id"])
                .values(status="completed", rows=count - 1, finished_at=now())
            )

    async def run(self):
        while True:
            try:
                await self.once()
            except Exception as exc:
                # Remains queued; retries survive process restarts and storage outages.
                log.warning("audit_export_failed", trace_id=None, error=type(exc).__name__)
            await asyncio.sleep(3)

    def start(self):
        self.task = asyncio.create_task(self.run())

    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
