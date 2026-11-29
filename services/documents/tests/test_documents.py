import hashlib
from pathlib import Path

import pytest
from conftest import (
    ADMIN,
    READER,
    assert_problem,
    assert_schema,
    completed,
    document,
    ingest_token,
    key,
    upload,
)
from sqlalchemy import func, select

from app.db.models import ConsumedEvent, Document, Outbox, Space, Version, new_id, now
from app.events.consumer import consume

ROOT = Path(__file__).resolve().parents[3]


async def test_upload_document_outbox_and_dedup(api, signing_key):
    client, store, sessions, _ = api
    item = await document(api)
    assert store.bucket_created
    response = await client.get(f"/v1/documents/{item['document_id']}", headers=ADMIN)
    assert_schema(response, "Document")
    assert response.json()["status"] == "pending"
    async with sessions() as session:
        events = list(await session.scalars(select(Outbox)))
        assert len(events) == 1
        payload = events[0].event["data"]
        assert payload["sha256"] == hashlib.sha256(b"%PDF-1.7 sample policy").hexdigest()
        assert payload["mode"] == "create"
        version = await session.get(Version, item["version_id"])
        assert not version.is_current
        space = await session.get(Space, "hr")
        assert space.slug == space.title == "hr"
        assert space.doc_count == 1
    await completed(api, item, signing_key)
    upload_id = await upload(api)
    duplicate = await client.post(
        "/v1/documents",
        headers=key(),
        json={"upload_id": upload_id, "space_id": "hr", "title": "Duplicate", "doc_type": "policy"},
    )
    assert_problem(duplicate, 409, "DUPLICATE_CONTENT")
    assert duplicate.json()["existing_document_id"] == item["document_id"]
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(Document)) == 1
        assert await session.scalar(select(func.count()).select_from(Outbox)) == 1


async def test_content_anchors_and_event_double_delivery(api, signing_key):
    client, _, sessions, _ = api
    item = await document(api)
    event, content = await completed(api, item, signing_key)
    path = f"/v1/documents/{item['document_id']}"
    before = await client.get(path, headers=ADMIN)
    response = await client.get(path + "/content", headers=READER)
    assert_schema(response, "DocumentContent")
    assert response.json()["chunks"][0]["anchor"] == "#chunk-one"
    assert 'id="chunk-one"' in response.json()["markdown"]
    async with sessions() as session, session.begin():
        assert not await consume(session, event)
    after = await client.get(path, headers=ADMIN)
    assert before.json() == after.json()
    assert before.headers["etag"] == after.headers["etag"]
    replay = await client.put(
        path.replace("/v1/", "/internal/v1/") + "/versions/1/content",
        json=content,
        headers={"X-Act-Token": ingest_token(signing_key)},
    )
    assert replay.status_code == 204
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(ConsumedEvent)) == 1


async def test_new_version_preserves_current_until_completion(api, signing_key):
    client, _, sessions, _ = api
    first = await document(api)
    await completed(api, first, signing_key)
    path = f"/v1/documents/{first['document_id']}"
    upload_id = await upload(api, b"%PDF-1.7 revised policy")
    response = await client.post(path + "/versions", headers=key(), json={"upload_id": upload_id})
    assert response.status_code == 202
    assert_schema(response, "AcceptedVersion")
    second = response.json()
    assert second["version_no"] == 2
    assert (await client.get(path + "/content", headers=READER)).json()["version_no"] == 1
    await completed(api, second, signing_key)
    assert (await client.get(path + "/content", headers=READER)).json()["version_no"] == 2
    versions = await client.get(path + "/versions", headers=READER)
    assert_schema(versions, "VersionPage")
    assert [(v["version_no"], v["is_current"], v["status"]) for v in versions.json()["items"]] == [
        (2, True, "ready"),
        (1, False, "archived"),
    ]
    version = await client.get(path + "/versions/2", headers=ADMIN)
    assert_schema(version, "DocumentVersion")


async def test_acl_batch_list_and_direct_id(api, signing_key):
    client = api[0]
    private = await document(api, space_id="finance", title="Private budget")
    await completed(api, private, signing_key)
    restricted = await document(api, b"restricted", acl=["finance-team"])
    await completed(api, restricted, signing_key)
    for item in (private, restricted):
        path = f"/v1/documents/{item['document_id']}"
        assert_problem(await client.get(path, headers=READER), 404)
        assert_problem(await client.get(path + "/content", headers=READER), 404)
        resolved = await client.post(
            "/v1/documents:batchResolve", headers=READER, json={"document_ids": [item["document_id"]]}
        )
        assert resolved.json() == {"items": [{"document_id": item["document_id"], "accessible": False}]}
    catalog = await client.get("/v1/documents", headers=READER)
    assert catalog.json()["items"] == []
    spaces = (await client.get("/v1/spaces", headers=READER)).json()["items"]
    assert all(space["id"] != "finance" for space in spaces)
    assert spaces[0]["doc_count"] == 0


async def test_etag_metadata_event_and_soft_delete(api, signing_key):
    client, _, sessions, _ = api
    item = await document(api)
    await completed(api, item, signing_key)
    path = f"/v1/documents/{item['document_id']}"
    original = await client.get(path, headers=ADMIN)
    assert_problem(await client.patch(path, headers=ADMIN, json={"title": "Changed"}), 422)
    assert_problem(
        await client.patch(path, headers={**ADMIN, "If-Match": '"old"'}, json={"title": "Changed"}), 412
    )
    result = await client.patch(
        path,
        headers={**ADMIN, "If-Match": original.headers["etag"]},
        json={"space_id": "finance", "acl": ["accountant"]},
    )
    assert result.status_code == 200
    assert_schema(result, "Document")
    assert result.headers["etag"] != original.headers["etag"]
    async with sessions() as session:
        events = list(await session.scalars(select(Outbox)))
        event = next(row.event for row in events if row.event["type"] == "documents.metadata.updated.v1")
        assert event["data"]["requires_reindex"] is True
        assert event["data"]["previous"] == {"space_id": "hr", "acl": []}
        assert (await session.get(Space, "hr")).doc_count == 0
        assert (await session.get(Space, "finance")).doc_count == 1
    deleted = await client.delete(path, headers=ADMIN)
    assert deleted.status_code == 202
    assert_schema(deleted, "DeleteAccepted")
    assert_problem(await client.get(path, headers=ADMIN), 410)
    assert (await client.get("/v1/documents", headers=ADMIN)).json()["items"] == []


async def test_pagination_and_validation(api):
    client = api[0]
    ids = [(await document(api, bytes([n + 1]), title=f"Document {n}"))["document_id"] for n in range(3)]
    first = await client.get("/v1/documents?limit=2&sort=title:asc", headers=ADMIN)
    assert_schema(first, "DocumentPage")
    next_page = await client.get(
        "/v1/documents",
        headers=ADMIN,
        params={"limit": 2, "sort": "title:asc", "cursor": first.json()["next_cursor"]},
    )
    returned = [item["id"] for item in first.json()["items"] + next_page.json()["items"]]
    assert len(returned) == len(set(returned)) == 3
    assert set(returned) == set(ids)
    assert_problem(await client.get("/v1/documents?limit=1000", headers=ADMIN), 422)
    assert_problem(await client.get("/v1/documents?cursor=", headers=ADMIN), 422)
    assert_problem(await client.get("/v1/documents?cursor=invalid", headers=ADMIN), 422)
    assert_problem(
        await client.post("/v1/documents:batchResolve", headers=READER, json={"document_ids": ["x"] * 101}),
        422,
    )


async def test_idempotency_same_request_and_changed_body(api):
    client, store, sessions, _ = api
    headers = key()
    body = {"file_name": "policy.pdf", "mime": "application/pdf", "size_bytes": 4}
    first = await client.post("/v1/uploads", headers=headers, json=body)
    second = await client.post("/v1/uploads", headers=headers, json=body)
    assert first.json() == second.json()
    assert_problem(await client.post("/v1/uploads", headers=headers, json={**body, "size_bytes": 5}), 409)
    upload_id = await upload(api)
    body = {"upload_id": upload_id, "space_id": "hr", "title": "Idempotent", "doc_type": "policy"}
    headers = key()
    first = await client.post("/v1/documents", headers=headers, json=body)
    second = await client.post("/v1/documents", headers=headers, json=body)
    assert first.status_code == second.status_code == 202
    assert first.json() == second.json()
    assert store.copy_count == 1
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(Outbox)) == 1


async def test_bad_upload_hash_size_and_mime(api):
    client = api[0]
    for upload_id in [await upload(api, sha256="0" * 64), await upload(api, size_bytes=999)]:
        response = await client.post(
            "/v1/documents",
            headers=key(),
            json={"upload_id": upload_id, "space_id": "hr", "title": "Bad file", "doc_type": "other"},
        )
        assert_problem(response, 422, "UPLOAD_MISMATCH")
    assert_problem(
        await client.post(
            "/v1/uploads",
            headers=key(),
            json={"file_name": "large.pdf", "mime": "application/pdf", "size_bytes": 52_428_801},
        ),
        422,
    )


async def test_space_projection_and_failed_event(api):
    client, _, sessions, _ = api
    item = await document(api)
    event = {
        "specversion": "1.0",
        "id": new_id(),
        "type": "access.policy.changed.v1",
        "data": {
            "action": "space_created",
            "space_id": "hr",
            "slug": "human-resources",
            "title": "HR policies",
        },
    }
    async with sessions() as session, session.begin():
        assert await consume(session, event)
        assert not await consume(session, event)
    spaces = (await client.get("/v1/spaces", headers=ADMIN)).json()["items"]
    assert spaces == [{"id": "hr", "slug": "human-resources", "title": "HR policies", "doc_count": 1}]
    failed = {
        "specversion": "1.0",
        "id": new_id(),
        "type": "ingest.failed.v1",
        "data": {
            "document_id": item["document_id"],
            "version_id": item["version_id"],
            "job_id": "job",
            "stage": "parse",
            "error": {"code": "PARSE_FAILED", "message": "Invalid PDF"},
            "attempts": 5,
            "occurred_at": now().isoformat(),
        },
    }
    async with sessions() as session, session.begin():
        assert await consume(session, failed)
        assert not await consume(session, failed)
    path = f"/v1/documents/{item['document_id']}"
    status = await client.get(path + "/status", headers=ADMIN)
    assert_schema(status, "ProcessingStatus")
    assert status.json()["status"] == "failed"
    assert_problem(await client.get(path, headers=READER), 404)


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("post", "/v1/uploads", {}),
        ("get", "/v1/documents", None),
        ("post", "/v1/documents", {}),
        ("get", "/v1/documents/missing", None),
        ("patch", "/v1/documents/missing", {}),
        ("delete", "/v1/documents/missing", None),
        ("get", "/v1/documents/missing/content", None),
        ("get", "/v1/documents/missing/versions", None),
        ("post", "/v1/documents/missing/versions", {}),
        ("get", "/v1/documents/missing/versions/1", None),
        ("get", "/v1/documents/missing/status", None),
        ("get", "/v1/documents/missing/related", None),
        ("get", "/v1/documents/missing/backlinks", None),
        ("post", "/v1/documents:batchResolve", {"document_ids": []}),
        ("get", "/v1/spaces", None),
    ],
)
async def test_all_public_routes_require_auth(api, method, path, body):
    assert_problem(await api[0].request(method, path, json=body), 401)


async def test_admin_required_and_scope_forbidden(api):
    client = api[0]
    assert_problem(
        await client.post(
            "/v1/uploads",
            headers=key(READER),
            json={"file_name": "x.pdf", "mime": "application/pdf", "size_bytes": 1},
        ),
        403,
    )
    assert_problem(
        await client.post(
            "/v1/documents",
            headers=key(),
            json={"upload_id": "missing", "space_id": "secret", "title": "X", "doc_type": "other"},
        ),
        403,
    )
    assert_problem(
        await client.put(
            "/internal/v1/documents/x/versions/1/content",
            headers=ADMIN,
            json={"markdown": "", "toc": [], "chunk_anchors": [], "page_count": 0},
        ),
        401,
    )


async def test_navigation_success(api, signing_key):
    from app.db.models import Link

    first = await document(api, b"first", tags=["policy"])
    second = await document(api, b"second", tags=["policy"])
    await completed(api, first, signing_key)
    await completed(api, second, signing_key)
    async with api[2]() as session, session.begin():
        session.add(
            Link(from_document_id=first["document_id"], to_document_id=second["document_id"], kind="wiki")
        )
    related = await api[0].get(f"/v1/documents/{first['document_id']}/related", headers=READER)
    assert_schema(related, "DocumentRefList")
    assert related.json()["items"][0]["document_id"] == second["document_id"]
    backlinks = await api[0].get(f"/v1/documents/{second['document_id']}/backlinks", headers=READER)
    assert_schema(backlinks, "DocumentRefList")
    assert backlinks.json()["items"][0]["document_id"] == first["document_id"]


async def test_outgoing_events_match_contract_schemas(api, signing_key):
    import json

    from jsonschema import Draft202012Validator, FormatChecker

    item = await document(api)
    await completed(api, item, signing_key)
    client, _, sessions, _ = api
    path = f"/v1/documents/{item['document_id']}"
    current = await client.get(path, headers=ADMIN)
    response = await client.patch(
        path, headers={**ADMIN, "If-Match": current.headers["etag"]}, json={"tags": ["new"]}
    )
    assert response.status_code == 200
    assert (await client.delete(path, headers=ADMIN)).status_code == 202
    async with sessions() as session:
        events = list(await session.scalars(select(Outbox)))
        assert len(events) == 3
        for row in events:
            event = row.event
            assert event["specversion"] == "1.0"
            assert event["id"] == row.id
            schema = json.loads(
                (ROOT / "contracts/schemas" / f"{event['type']}.json").read_text(encoding="utf-8")
            )
            Draft202012Validator(schema, format_checker=FormatChecker()).validate(event["data"])


async def test_cached_navigation_rechecks_acl(api, signing_key):
    first = await document(api, b"first", tags=["policy"])
    second = await document(api, b"second", tags=["policy"])
    await completed(api, first, signing_key)
    await completed(api, second, signing_key)
    client = api[0]
    related_path = f"/v1/documents/{first['document_id']}/related"
    target_path = f"/v1/documents/{second['document_id']}"
    assert len((await client.get(related_path, headers=READER)).json()["items"]) == 1
    batch_body = {"document_ids": [second["document_id"]]}
    assert (await client.post("/v1/documents:batchResolve", headers=READER, json=batch_body)).json()["items"][
        0
    ]["accessible"]
    current = await client.get(target_path, headers=ADMIN)
    response = await client.patch(
        target_path, headers={**ADMIN, "If-Match": current.headers["etag"]}, json={"acl": ["restricted-team"]}
    )
    assert response.status_code == 200
    assert (await client.get(related_path, headers=READER)).json()["items"] == []
    assert (await client.post("/v1/documents:batchResolve", headers=READER, json=batch_body)).json() == {
        "items": [{"document_id": second["document_id"], "accessible": False}]
    }
