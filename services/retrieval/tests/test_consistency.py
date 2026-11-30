import asyncio
from datetime import UTC, datetime
from uuid import uuid4

from conftest import ADMIN, READER, assert_problem, chunk, namespace, search

from app.db.repository import execute
from app.events.consumer import consume


async def test_swap_with_twenty_concurrent_searches(api):
    old = await namespace(api, chunks=[chunk("old", text="Отпуск старая редакция")])
    new = await namespace(api, generation="two", active=False,
                          chunks=[chunk("new", text="Отпуск новая редакция")])
    gate = asyncio.Event()

    async def reader():
        await gate.wait()
        return await search(api, rerank={"enabled": False})

    readers = [asyncio.create_task(reader()) for _ in range(20)]
    gate.set()
    response = await api[0].post(
        f"/v1/index/namespaces/{new}:swap", headers=ADMIN, json={"alias": "space-hr"},
    )
    assert response.status_code == 200
    assert response.json()["previous_namespace"] == old
    for result in await asyncio.gather(*readers):
        assert {h["chunk_id"] for h in result["results"]} in ({"old"}, {"new"})
    assert {h["chunk_id"] for h in (await search(api))["results"]} == {"new"}


async def test_exported_snapshot_survives_swap_and_immediate_cleanup(api):
    old = await namespace(api, chunks=[chunk("old")])
    new = await namespace(api, generation="new", active=False, chunks=[chunk("new")])
    sessions = api[3]
    async with sessions() as reader, reader.begin():
        await execute(reader, "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        snapshot = (await execute(reader, "SELECT pg_export_snapshot()")).scalar_one()
        assert (await execute(reader, "SELECT namespace_id FROM aliases")).scalar_one() == old
        response = await api[0].post(
            f"/v1/index/namespaces/{new}:swap", headers=ADMIN,
            json={"alias": "space-hr", "retain_previous_minutes": 0},
        )
        assert response.status_code == 200
        from app.db.repository import cleanup
        async with sessions() as writer, writer.begin():
            await cleanup(writer)
        # Snapshot still sees the complete previous namespace after physical deletion commits.
        assert (await execute(reader, "SELECT id FROM chunks WHERE namespace_id=:ns",
                              {"ns": old})).scalar_one() == "old"
        service = api[4].state.search
        params = {
            "spaces": ["hr"], "principal": ["reader"], "namespaces": [old],
            "documents": None, "doc_types": None, "language": None, "updated_after": None,
            "query": "отпуск", "vector_limit": 50, "lexical_limit": 50,
        }
        vector, lexical = await asyncio.gather(
            service.branch(snapshot, params, "vector", [1.0]+[0.0]*1023),
            service.branch(snapshot, params, "lexical"),
        )
        assert [hit["chunk_id"] for hit in vector[0]] == ["old"]
        assert [hit["chunk_id"] for hit in lexical[0]] == ["old"]


def event(kind, doc="doc-1", **data):
    return {
        "specversion": "1.0", "id": str(uuid4()), "type": kind, "source": "documents",
        "data": {"document_id": doc, "occurred_at": datetime.now(UTC).isoformat(), **data},
    }


async def test_event_deduplication_acl_and_delete_tombstone(api):
    name = await namespace(api, chunks=[chunk("a")])
    sessions = api[3]
    update = event("documents.metadata.updated.v1", changes={"acl": ["secret"], "doc_type": "policy"})
    async with sessions() as session, session.begin():
        assert await consume(session, update)
    async with sessions() as session, session.begin():
        before = (await execute(session, "SELECT revision FROM index_state")).scalar_one()
        assert await consume(session, update) is False
        after = (await execute(session, "SELECT revision FROM index_state")).scalar_one()
        assert before == after
    assert (await search(api))["results"] == []
    result = await search(api, headers={"X-Dev-User": "reader:secret:hr"},
                          filters={"doc_type": ["policy"]})
    assert len(result["results"]) == 1
    deletion = event("documents.deleted.v1")
    async with sessions() as session, session.begin():
        assert await consume(session, deletion)
    async with sessions() as session, session.begin():
        assert await consume(session, deletion) is False
    # Ingest replay must not resurrect a document deleted through the event stream.
    response = await api[0].post(
        f"/v1/index/namespaces/{name}/chunks:batchUpsert", headers=ADMIN,
        json={"embedding_model": "bge-m3", "chunks": [chunk("a")]},
    )
    assert response.status_code == 200
    assert (await search(api, headers={"X-Dev-User": "reader:secret:hr"}))["results"] == []


async def test_neighbors_same_version_and_acl(api):
    await namespace(api, chunks=[
        chunk("seed", text="Уникальныйтермин", ordinal=1),
        chunk("neighbor", text="Пояснение", ordinal=2),
        chunk("denied", text="Секретное пояснение", ordinal=0, acl=["secret"]),
        chunk("other-version", text="Другая редакция", ordinal=2, version_id="v0"),
    ])
    result = await search(api, query="уникальныйтермин", mode="lexical",
                          rerank={"enabled": False})
    assert {h["chunk_id"] for h in result["results"]} == {"seed", "neighbor"}


async def test_idempotency_and_reindex_scope(api):
    from uuid import uuid4
    key = str(uuid4())
    headers = {**ADMIN, "Idempotency-Key": key}
    payload = {"space_id": "hr", "generation": "idempotent"}
    first = await api[0].post("/v1/index/namespaces", headers=headers, json=payload)
    second = await api[0].post("/v1/index/namespaces", headers=headers, json=payload)
    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    assert_problem(await api[0].post("/v1/index/namespaces", headers=headers,
                                    json={**payload, "generation": "different"}), 409)
    await namespace(api, space="finance", chunks=[chunk("foreign", space="finance")])
    response = await api[0].post(
        "/v1/index/reindex-hint", headers={"X-Dev-User": "admin:admin:hr"},
        json={"document_id": "doc-1", "acl": []},
    )
    assert_problem(response, 403)


async def test_batch_size_and_generation_validation(api):
    name = await namespace(api, active=False)
    path = f"/v1/index/namespaces/{name}/chunks:batchUpsert"
    assert_problem(await api[0].post(path, headers=ADMIN, json={
        "embedding_model": "bge-m3", "chunks": [chunk(str(i)) for i in range(501)],
    }), 422)
    assert_problem(await api[0].post(
        path, headers={**ADMIN, "Content-Type": "application/json"}, content=b"x"*(8*1024*1024+1)
    ), 413)
    response = await api[0].post("/v1/index/namespaces", headers=READER,
                                 json={"space_id": "hr", "generation": "no"})
    assert_problem(response, 403)
