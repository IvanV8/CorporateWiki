import json
from hashlib import sha256
from time import perf_counter

from sqlalchemy import text

from app.domain.errors import Problem

# Every read of chunks, including neighbors, uses this SQL predicate BEFORE LIMIT.
ACL = """
    c.space_id = ANY(CAST(:spaces AS text[])) AND c.is_deleted = false
    AND (cardinality(c.acl) = 0 OR c.acl && CAST(:principal AS text[]))
"""
FILTERS = """
    AND (CAST(:documents AS text[]) IS NULL OR c.document_id = ANY(CAST(:documents AS text[])))
    AND (CAST(:doc_types AS text[]) IS NULL OR m.doc_type = ANY(CAST(:doc_types AS text[])))
    AND (CAST(:language AS text) IS NULL OR m.language = :language)
    AND (CAST(:updated_after AS timestamptz) IS NULL
         OR coalesce(m.updated_at, c.updated_at) > CAST(:updated_after AS timestamptz))
"""
COLUMNS = """c.id AS chunk_id, c.namespace_id, c.document_id, c.version_id, c.space_id,
    c.ordinal, c.heading_path, c.text, c.anchor, c.page_from, c.page_to, c.char_start, c.char_end"""


async def execute(session, statement, params=None):
    return await session.execute(text(statement), params or {})


async def bump_revision(session):
    # Serializes mutations, including event projections, across all replicas.
    return (await execute(
        session, "UPDATE index_state SET revision=revision+1 WHERE id=1 RETURNING revision"
    )).scalar_one()


async def revision(session):
    return (await execute(session, "SELECT revision FROM index_state WHERE id=1")).scalar_one()


async def namespace_row(session, name, spaces):
    row = (await execute(session, """
        SELECT id, name AS namespace, space_id, status, created_at FROM namespaces
        WHERE name=:name AND space_id=ANY(CAST(:spaces AS text[])) FOR UPDATE
    """, {"name": name, "spaces": list(spaces)})).mappings().one_or_none()
    if row is None:
        raise Problem(404, "NAMESPACE_NOT_FOUND")
    return dict(row)


async def list_namespaces(session, spaces, alias=None):
    rows = (await execute(session, """
        SELECT n.name AS namespace, n.space_id, n.status, a.alias, n.created_at,
               (SELECT count(*) FROM chunks c WHERE c.namespace_id=n.id
                AND NOT c.is_deleted) AS chunk_count
        FROM namespaces n LEFT JOIN aliases a ON a.namespace_id=n.id
        WHERE n.space_id=ANY(CAST(:spaces AS text[]))
          AND (CAST(:alias AS text) IS NULL OR a.alias=:alias)
        ORDER BY n.created_at, n.name
    """, {"spaces": list(spaces), "alias": alias})).mappings()
    return [{k: v for k, v in row.items() if v is not None} for row in rows]


async def create_namespace(session, body, user):
    if body.space_id not in user.spaces:
        raise Problem(403, "SPACE_FORBIDDEN")
    name = f"{body.space_id}-{body.generation}"
    row = (await execute(session, """
        INSERT INTO namespaces(id,name,space_id,status)
        VALUES (:name,:name,:space,'building') ON CONFLICT DO NOTHING
        RETURNING name AS namespace, space_id, status, created_at
    """, {"name": name, "space": body.space_id})).mappings().one_or_none()
    if row is None:
        raise Problem(409, "NAMESPACE_EXISTS")
    if body.mode == "live":
        alias = "space-" + body.space_id
        existing = (await execute(session, "SELECT 1 FROM aliases WHERE alias=:alias",
                                  {"alias": alias})).scalar()
        if existing:
            raise Problem(409, "ALIAS_EXISTS")
        await swap(session, name, alias, 10, user.spaces)
        row = dict(row)
        row.update(status="active", alias=alias)
    return dict(row)


async def swap(session, name, alias, retain, spaces):
    target = await namespace_row(session, name, spaces)
    if alias != "space-" + target["space_id"]:
        raise Problem(422, "ALIAS_SPACE_MISMATCH")
    previous = (await execute(session, """
        SELECT n.id, n.name FROM aliases a JOIN namespaces n ON n.id=a.namespace_id
        WHERE a.alias=:alias FOR UPDATE OF a
    """, {"alias": alias})).mappings().one_or_none()
    # The revision row acquired by the caller also serializes first alias creation.
    await execute(session, """
        INSERT INTO aliases(alias,namespace_id) VALUES (:alias,:ns)
        ON CONFLICT (alias) DO UPDATE SET namespace_id=EXCLUDED.namespace_id, updated_at=now()
    """, {"alias": alias, "ns": target["id"]})
    await execute(session, """
        UPDATE namespaces SET status='active', retire_at=NULL WHERE id=:ns
    """, {"ns": target["id"]})
    if previous and previous["id"] != target["id"]:
        await execute(session, """
            UPDATE namespaces SET status='retired',
                retire_at=now()+make_interval(mins => :retain)
            WHERE id=:previous AND NOT EXISTS (
                SELECT 1 FROM aliases WHERE namespace_id=:previous)
        """, {"previous": previous["id"], "retain": retain})
    return {
        "alias": alias, "active_namespace": name,
        "previous_namespace": previous["name"] if previous else "",
    }


async def drop_namespace(session, name, spaces):
    ns = await namespace_row(session, name, spaces)
    active = (await execute(session, "SELECT 1 FROM aliases WHERE namespace_id=:ns",
                            {"ns": ns["id"]})).scalar()
    if active:
        raise Problem(409, "NAMESPACE_ACTIVE")
    await execute(session, "DELETE FROM namespaces WHERE id=:ns", {"ns": ns["id"]})


async def stats(session, name, spaces):
    ns = await namespace_row(session, name, spaces)
    row = (await execute(session, """
        SELECT count(*) AS chunk_count, count(DISTINCT document_id) AS document_count,
               coalesce(sum(pg_column_size(c)),0)::bigint AS size_bytes,
               max(updated_at) AS last_updated_at
        FROM chunks c WHERE namespace_id=:ns AND NOT is_deleted
    """, {"ns": ns["id"]})).mappings().one()
    return {"namespace": name, **{k: v for k, v in row.items() if v is not None}}


async def upsert(session, name, body, spaces, models, headers):
    start = perf_counter()
    ns = await namespace_row(session, name, spaces)
    chunks = {chunk.chunk_id: chunk for chunk in body.chunks}
    for chunk in chunks.values():
        if chunk.space_id != ns["space_id"] or chunk.space_id not in spaces:
            raise Problem(422, "CHUNK_SPACE_MISMATCH")
    # Check all IDs before issuing model calls; the mutation lock prevents a race.
    owners = (await execute(session, """
        SELECT id,namespace_id,document_id,version_id FROM chunks
        WHERE id=ANY(CAST(:ids AS text[]))
    """, {"ids": list(chunks)})).mappings()
    if any(
        row["namespace_id"] != ns["id"]
        and (row["document_id"] != chunks[row["id"]].document_id
             or row["version_id"] != chunks[row["id"]].version_id)
        for row in owners
    ):
        raise Problem(422, "CHUNK_NAMESPACE_MISMATCH")
    missing = [chunk for chunk in chunks.values() if chunk.embedding is None]
    generated = {}
    if missing:
        try:
            vectors = await models.embed([c.text for c in missing], body.embedding_model, headers)
        except Exception as exc:
            raise Problem(503, "MODELS_UNAVAILABLE") from exc
        generated = dict(zip([c.chunk_id for c in missing], vectors, strict=True))
    for chunk in chunks.values():
        values = chunk.model_dump(exclude={"embedding"})
        values["id"] = values.pop("chunk_id")
        values["ns"] = ns["id"]
        # Apply the latest local authorization projection, including tombstones.
        metadata = (await execute(session, """
            SELECT * FROM document_metadata WHERE document_id=:document_id
        """, values)).mappings().one_or_none()
        values["deleted"] = bool(metadata and metadata["is_deleted"])
        if metadata:
            if metadata["space_id"] is not None:
                values["space_id"] = metadata["space_id"]
            if metadata["acl"] is not None:
                values["acl"] = metadata["acl"]
        await execute(session, """
            INSERT INTO chunks(
                id,namespace_id,document_id,version_id,space_id,acl,ordinal,heading_path,
                text,token_count,anchor,page_from,page_to,char_start,char_end,content_hash,is_deleted
            ) VALUES (
                :id,:ns,:document_id,:version_id,:space_id,:acl,:ordinal,:heading_path,
                :text,:token_count,:anchor,:page_from,:page_to,:char_start,:char_end,:content_hash,:deleted
            ) ON CONFLICT (id) DO UPDATE SET
                namespace_id=EXCLUDED.namespace_id,
                document_id=EXCLUDED.document_id, version_id=EXCLUDED.version_id,
                space_id=EXCLUDED.space_id, acl=EXCLUDED.acl, ordinal=EXCLUDED.ordinal,
                heading_path=EXCLUDED.heading_path, text=EXCLUDED.text,
                token_count=EXCLUDED.token_count, anchor=EXCLUDED.anchor,
                page_from=EXCLUDED.page_from, page_to=EXCLUDED.page_to,
                char_start=EXCLUDED.char_start, char_end=EXCLUDED.char_end,
                content_hash=EXCLUDED.content_hash, is_deleted=EXCLUDED.is_deleted, updated_at=now()
            WHERE chunks.namespace_id=EXCLUDED.namespace_id
               OR (chunks.document_id=EXCLUDED.document_id
                   AND chunks.version_id=EXCLUDED.version_id)
        """, values)
        vector = chunk.embedding if chunk.embedding is not None else generated[chunk.chunk_id]
        if not any(vector):
            raise Problem(422, "ZERO_EMBEDDING")
        await execute(session, """
            INSERT INTO embeddings(chunk_id,model,dim,vector)
            VALUES (:id,:model,:dim,CAST(:vector AS vector))
            ON CONFLICT (chunk_id) DO UPDATE SET
                model=EXCLUDED.model,dim=EXCLUDED.dim,vector=EXCLUDED.vector
        """, {"id": chunk.chunk_id, "model": body.embedding_model, "dim": len(vector),
              "vector": json.dumps(vector)})
    return {"upserted": len(chunks), "skipped": len(body.chunks)-len(chunks),
            "timings": {"write_ms": (perf_counter()-start)*1000, "index_ms": 0.0}}


async def delete_chunks(session, name, body, spaces):
    ns = await namespace_row(session, name, spaces)
    result = await execute(session, """
        UPDATE chunks SET is_deleted=true, updated_at=now()
        WHERE namespace_id=:ns AND document_id=:doc AND NOT is_deleted
          AND (CAST(:version AS text) IS NULL OR version_id=:version)
    """, {"ns": ns["id"], "doc": body.document_id, "version": body.version_id})
    return {"deleted": result.rowcount}


async def reindex(session, body, spaces=None):
    if spaces is not None:
        if body.space_id is not None and body.space_id not in spaces:
            raise Problem(403, "SPACE_FORBIDDEN")
        # A document-wide ACL operation must not affect a document outside the caller's scope.
        outside = (await execute(session, """
            SELECT 1 FROM chunks WHERE document_id=:doc
              AND NOT (space_id=ANY(CAST(:spaces AS text[]))) LIMIT 1
        """, {"doc": body.document_id, "spaces": list(spaces)})).scalar()
        if outside:
            raise Problem(403, "SPACE_FORBIDDEN")
        existing = (await execute(session, """
            SELECT space_id FROM document_metadata WHERE document_id=:doc
        """, {"doc": body.document_id})).scalar()
        if existing is not None and existing not in spaces:
            raise Problem(403, "SPACE_FORBIDDEN")
    await execute(session, """
        INSERT INTO document_metadata(document_id,space_id,acl)
        VALUES (:doc,:space,CAST(:acl AS text[]))
        ON CONFLICT (document_id) DO UPDATE SET
          space_id=coalesce(EXCLUDED.space_id,document_metadata.space_id),
          acl=coalesce(EXCLUDED.acl,document_metadata.acl), updated_at=now()
    """, {"doc": body.document_id, "space": body.space_id, "acl": body.acl})
    await execute(session, """
        UPDATE chunks SET space_id=coalesce(CAST(:space AS text),space_id),
          acl=coalesce(CAST(:acl AS text[]),acl), updated_at=now()
        WHERE document_id=:doc
    """, {"doc": body.document_id, "space": body.space_id, "acl": body.acl})


async def cleanup(session):
    # Follow the same lock order as API mutations without invalidating idle caches.
    await execute(session, "SELECT revision FROM index_state WHERE id=1 FOR UPDATE")
    namespaces = await execute(session, """
        DELETE FROM namespaces n WHERE status='retired' AND retire_at<=now()
          AND NOT EXISTS (SELECT 1 FROM aliases a WHERE a.namespace_id=n.id)
    """)
    # Keep tombstones for a short retention period to allow in-flight readers to finish.
    chunks = await execute(session, """
        DELETE FROM chunks WHERE is_deleted AND updated_at < now()-interval '10 minutes'
    """)
    if namespaces.rowcount or chunks.rowcount:
        await bump_revision(session)
    await execute(session, "DELETE FROM idempotency WHERE created_at<now()-interval '1 day'")


async def idempotent(session, key, fingerprint_data, operation):
    if key is None:
        return await operation()
    fingerprint = sha256(json.dumps(fingerprint_data, sort_keys=True).encode()).hexdigest()
    prior = (await execute(session, """
        SELECT fingerprint,response FROM idempotency WHERE key=:key
    """, {"key": key})).mappings().one_or_none()
    if prior:
        if prior["fingerprint"] != fingerprint:
            raise Problem(409, "IDEMPOTENCY_CONFLICT")
        return prior["response"]
    result = await operation()
    await execute(session, """
        INSERT INTO idempotency(key,fingerprint,response)
        VALUES (:key,:fingerprint,CAST(:response AS jsonb))
    """, {"key": key, "fingerprint": fingerprint,
          "response": json.dumps(result, default=lambda value: value.isoformat())})
    return result
