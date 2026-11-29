import pytest
from conftest import assert_problem
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.api.auth import Principal
from app.api.schemas import ParsedContent
from app.db.models import Document
from app.db.repository import visible
from app.domain.errors import Problem
from app.domain.service import cursor_decode, cursor_encode, safe_name, validate_anchors
from app.events.worker import EventWorker


def test_safe_upload_name_and_cursor():
    assert safe_name("../../payroll.pdf") == "payroll.pdf"
    assert safe_name("C:\\private\\payroll.pdf") == "payroll.pdf"
    assert "/" not in safe_name("folder/with spaces.pdf")
    payload = {"id": "alpha", "value": "Заголовок", "filters": "abc"}
    assert cursor_decode(cursor_encode(payload)) == payload
    with pytest.raises(Problem, match="INVALID_CURSOR"):
        cursor_decode("[]")


def test_acl_is_in_sql():
    reader = Principal("reader", ("employee",), ("hr",))
    query = select(Document).where(*visible(reader))
    compiled = str(query.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "documents.space_id IN ('hr')" in compiled
    assert "documents.acl &&" in compiled
    assert "documents.deleted_at IS NULL" in compiled
    assert "documents.status = 'ready'" in compiled
    assert "documents.current_version_id IS NOT NULL" in compiled


def test_validate_anchor_rejects_missing_markup():
    content = ParsedContent(
        markdown="# Heading",
        toc=[],
        chunk_anchors=[{"chunk_id": "one", "heading_path": "Heading", "anchor": "#chunk-one"}],
        page_count=1,
    )
    with pytest.raises(Problem, match="ANCHOR_NOT_FOUND"):
        validate_anchors(content)
    content.markdown = '<a data-id="chunk-one"></a>'
    with pytest.raises(Problem, match="ANCHOR_NOT_FOUND"):
        validate_anchors(content)
    content.markdown = '<a id="chunk-one"></a>\n# Heading'
    validate_anchors(content)


async def test_progress_cannot_replace_current_version(api, signing_key):
    from conftest import ADMIN, READER, completed, document, key, upload

    from app.db.models import new_id, now
    from app.events.consumer import consume

    first = await document(api)
    await completed(api, first, signing_key)
    upload_id = await upload(api, b"second source")
    path = f"/v1/documents/{first['document_id']}"
    second = (await api[0].post(path + "/versions", headers=key(), json={"upload_id": upload_id})).json()
    event = {
        "specversion": "1.0",
        "id": new_id(),
        "type": "ingest.stage.changed.v1",
        "data": {
            "document_id": first["document_id"],
            "version_id": second["version_id"],
            "job_id": "job-2",
            "stage": "embedding",
            "progress": 65,
            "occurred_at": now().isoformat(),
        },
    }
    async with api[2]() as session, session.begin():
        assert await consume(session, event)
        assert not await consume(session, event)
    response = await api[0].get(path + "/status", headers=ADMIN)
    assert response.json()["stage"] == "embedding"
    assert response.json()["progress"] == 65
    assert (await api[0].get(path + "/content", headers=READER)).json()["version_no"] == 1


async def test_outbox_relay_retries_and_dlq(api):
    from conftest import document
    from sqlalchemy import select

    from app.db.models import DeadLetter, Outbox, now

    await document(api)
    worker = EventWorker(api[3].state.settings, api[2])

    class BrokenBus:
        async def publish(self, *args, **kwargs):
            raise OSError("NATS unavailable")

    worker.js = BrokenBus()
    for _ in range(5):
        await worker.relay_once()
        async with api[2]() as session, session.begin():
            row = await session.scalar(select(Outbox))
            row.next_attempt_at = now()
    async with api[2]() as session:
        row = await session.scalar(select(Outbox))
        assert row.attempts == 5
        assert row.published_at is None
        dead = await session.get(DeadLetter, f"out:{row.id}")
        assert dead.event == row.event
    await worker.relay_once()
    async with api[2]() as session:
        assert (await session.scalar(select(Outbox))).attempts == 5


async def test_ready_checks_dependencies(api):
    response = await api[0].get("/readyz")
    assert response.status_code == 200
    api[1].bucket_created = False
    assert_problem(await api[0].get("/readyz"), 503, "NOT_READY")
