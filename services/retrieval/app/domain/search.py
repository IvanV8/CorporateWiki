import asyncio
import json
import re
from time import perf_counter

import structlog
from prometheus_client import Counter

from app.db.repository import ACL, COLUMNS, FILTERS, execute, revision
from app.domain.errors import Problem
from app.domain.ranking import RRF_K, cache_key, fuse, limit_hits, public_hits

log = structlog.get_logger()
DEGRADED = Counter("retrieval_degraded_mode_total", "Search fallback", ["stage"])


def milliseconds(start):
    return (perf_counter() - start) * 1000


class SearchService:
    def __init__(self, sessions, models, redis, settings):
        self.sessions, self.models, self.redis, self.settings = sessions, models, redis, settings
        # A search uses at most three connections while its exported snapshot is alive.
        self.slots = asyncio.Semaphore(8)

    async def cache_get(self, key):
        try:
            async with asyncio.timeout(0.05):
                value = await self.redis.get(key)
                return json.loads(value) if value else None
        except Exception:
            return None

    async def cache_set(self, key, result):
        try:
            async with asyncio.timeout(0.05):
                await self.redis.set(key, json.dumps(result), ex=300)
        except Exception:
            log.warning("search_cache_unavailable")

    async def branch(self, snapshot, params, channel, vector=None):
        started = perf_counter()
        if not re.fullmatch(r"[0-9A-Fa-f-]+", snapshot):
            raise RuntimeError("Unexpected PostgreSQL snapshot identifier")
        async with self.sessions() as session, session.begin():
            await execute(session, "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            # PostgreSQL SET does not accept a bind parameter here. Only the server-generated,
            # strictly validated snapshot identifier is interpolated.
            await execute(session, f"SET TRANSACTION SNAPSHOT '{snapshot}'")
            common = f"""
                FROM chunks c LEFT JOIN document_metadata m ON m.document_id=c.document_id
                WHERE c.namespace_id=ANY(CAST(:namespaces AS text[])) AND {ACL} {FILTERS}
            """
            values = dict(params)
            if channel == "vector":
                await execute(session, "SELECT set_config('hnsw.ef_search',:ef,true)",
                              {"ef": str(self.settings.hnsw_ef_search)})
                dim = len(vector)
                values.update(vector=json.dumps(vector), dim=dim,
                              model=self.settings.embedding_model, limit=params["vector_limit"])
                # Match the partial HNSW expression for bge-m3. Other valid dimensions
                # use exact cosine distance rather than silently truncating vectors.
                expression = (
                    "CAST(e.vector AS vector(1024))" if dim == 1024 else "e.vector"
                )
                common = f"""
                    FROM chunks c JOIN embeddings e ON e.chunk_id=c.id
                    LEFT JOIN document_metadata m ON m.document_id=c.document_id
                    WHERE c.namespace_id=ANY(CAST(:namespaces AS text[]))
                      AND e.model=:model AND e.dim=:dim AND {ACL} {FILTERS}
                """
                dim_condition = " AND e.dim=1024" if dim == 1024 else ""
                sql = f"""
                    SELECT {COLUMNS}, 1-({expression} <=> CAST(:vector AS vector)) AS score_vector
                    {common} {dim_condition}
                    ORDER BY {expression} <=> CAST(:vector AS vector) LIMIT :limit
                """
            else:
                values["limit"] = params["lexical_limit"]
                sql = f"""
                    SELECT {COLUMNS},
                        ts_rank_cd(c.tsv,websearch_to_tsquery('russian',:query))
                        + CASE WHEN length(:query)<=32 THEN similarity(c.text,:query) ELSE 0 END
                        AS score_lexical
                    {common}
                      AND (c.tsv @@ websearch_to_tsquery('russian',:query)
                           OR (length(:query)<=32 AND c.text % :query))
                    ORDER BY score_lexical DESC, c.id LIMIT :limit
                """
            rows = (await execute(session, sql, values)).mappings().all()
        return [dict(row) for row in rows], milliseconds(started)

    async def neighbors(self, session, seeds, params, window):
        expanded = []
        seed_ids = {hit["chunk_id"] for hit in seeds}
        for seed in seeds:
            expanded.append(seed)
            # Only static SQL fragments are interpolated; all request values are bound parameters.
            rows = (await execute(session, f"""
                SELECT {COLUMNS} FROM chunks c
                LEFT JOIN document_metadata m ON m.document_id=c.document_id
                WHERE c.namespace_id=:ns AND c.document_id=:doc AND c.version_id=:version
                  AND c.ordinal BETWEEN :low AND :high AND {ACL} {FILTERS}
                ORDER BY abs(c.ordinal-:ordinal),c.ordinal,c.id
            """, {**params, "ns": seed["namespace_id"], "doc": seed["document_id"],  # noqa: S608
                  "version": seed["version_id"], "ordinal": seed["ordinal"],
                  "low": seed["ordinal"]-window, "high": seed["ordinal"]+window})).mappings()
            for row in rows:
                if row["chunk_id"] not in seed_ids:
                    expanded.append({**dict(row), "score_fused": seed["score_fused"]})
        return expanded

    async def search(self, body, user, headers=None, playground=False):
        start = perf_counter()
        spaces = sorted(set(user.spaces).intersection(
            body.space_ids if body.space_ids is not None else user.spaces
        ))
        principal = sorted({user.id, *user.roles, *user.groups})
        timings = {}
        stages = {"vector": [], "lexical": [], "fused": [], "reranked": []}
        result = {"results": [], "total_candidates": 0, "acl_scope": spaces,
                  "cache_hit": False, "timings": timings}
        if playground:
            result.update(stages=stages, rrf_k=RRF_K)
        if not spaces:
            timings["total_ms"] = milliseconds(start)
            return result
        async with self.slots, self.sessions() as session, session.begin():
            await execute(session, "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            current_revision = await revision(session)
            key = cache_key(body, spaces, principal, current_revision, playground)
            if body.cache:
                cached = await self.cache_get(key)
                if cached:
                    cached["cache_hit"] = True
                    cached["timings"] = {**cached["timings"], "total_ms": milliseconds(start)}
                    return cached
            namespaces = list((await execute(session, """
                SELECT a.namespace_id FROM aliases a JOIN namespaces n ON n.id=a.namespace_id
                WHERE a.alias=ANY(CAST(:aliases AS text[]))
                  AND n.space_id=ANY(CAST(:spaces AS text[]))
            """, {"aliases": ["space-"+space for space in spaces], "spaces": spaces})).scalars())
            if not namespaces:
                timings["total_ms"] = milliseconds(start)
                return result
            snapshot = (await execute(session, "SELECT pg_export_snapshot()")).scalar_one()
            params = {
                "spaces": spaces, "principal": principal, "namespaces": namespaces,
                "documents": body.filters.document_ids, "doc_types": body.filters.doc_type,
                "language": body.filters.language, "updated_after": body.filters.updated_after,
                "query": body.query, "vector_limit": body.vector_candidates,
                "lexical_limit": body.lexical_candidates,
            }
            vector = None
            if body.mode != "lexical":
                step = perf_counter()
                try:
                    vector = (await self.models.embed([body.query], headers=headers))[0]
                except Exception as exc:
                    if not self.settings.lexical_fallback:
                        raise Problem(503, "MODELS_UNAVAILABLE") from exc
                    timings["degraded"] = True
                    DEGRADED.labels("embedding").inc()
                timings["embed_ms"] = milliseconds(step)
            # Both independent connections import the coordinator's MVCC snapshot.
            jobs, channels = [], []
            if vector is not None:
                jobs.append(self.branch(snapshot, params, "vector", vector))
                channels.append("vector")
            if body.mode != "vector" or vector is None:
                jobs.append(self.branch(snapshot, params, "lexical"))
                channels.append("lexical")
            tasks = [asyncio.create_task(job) for job in jobs]
            try:
                outputs = await asyncio.gather(*tasks)
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            raw = {"vector": [], "lexical": []}
            for channel, (hits, elapsed) in zip(channels, outputs, strict=True):
                raw[channel] = hits
                timings[channel+"_ms"] = elapsed
                stages[channel] = public_hits(hits, body.include_text)
            step = perf_counter()
            fused = fuse(raw["vector"], raw["lexical"])
            timings["fusion_ms"] = milliseconds(step)
            result["total_candidates"] = len(fused)
            stages["fused"] = public_hits(fused, body.include_text)
            ranked = fused
            if not body.rerank.enabled:
                timings["degraded"] = True
                DEGRADED.labels("rerank_disabled").inc()
            if body.rerank.enabled and fused:
                step = perf_counter()
                try:
                    ranked = await self.models.rerank(
                        body.query, fused[:body.rerank.top_n], body.rerank.top_n, headers
                    )
                    if body.rerank.threshold is not None:
                        ranked = [h for h in ranked if h["score_rerank"] >= body.rerank.threshold]
                except Exception as exc:
                    log.warning("rerank_failed", error=f"{type(exc).__name__}: {exc}")
                    ranked = fused
                    timings["degraded"] = True
                    DEGRADED.labels("rerank").inc()
                timings["rerank_ms"] = milliseconds(step)
            stages["reranked"] = public_hits(ranked, body.include_text)
            # Seeds are chosen first; neighbors never displace a higher-ranked seed.
            seeds = limit_hits(ranked, body.top_k, body.max_chunks_per_document)
            expanded = seeds
            if body.expand_neighbors.enabled and body.expand_neighbors.window and seeds:
                expanded = await self.neighbors(
                    session, seeds, params, body.expand_neighbors.window
                )
                # Keep all top-ranked seeds ahead of the additional context.
                expanded = seeds + [h for h in expanded if h["chunk_id"] not in {
                    seed["chunk_id"] for seed in seeds
                }]
            selected = limit_hits(expanded, body.top_k, body.max_chunks_per_document)
            result["results"] = public_hits(selected, body.include_text)
            timings["total_ms"] = milliseconds(start)
            if body.cache and selected:
                await self.cache_set(key, result)
            timings["total_ms"] = milliseconds(start)
            return result
