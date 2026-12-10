import asyncio
import hashlib
from contextlib import aclosing
from time import monotonic

import anyio
import structlog
from prometheus_client import Counter
from sqlalchemy import select
from sqlalchemy import text as sql_text

from app.db.models import Citation, DeletedDocument, Message, Outbox, Session, new_id, now
from app.domain.context import SYSTEM_PROMPT, CitationFilter, make_context

log = structlog.get_logger()
DEGRADED = Counter("chat_degraded_total", "Degraded chat turns", ["reason"])


def relevant(response):
    return [
        hit
        for hit in response.get("results", [])
        if hit.get("text") and float(hit.get("score_rerank", hit.get("score_fused", 0))) >= 0.05
    ][:6]


async def document_locks(db, document_ids):
    # Serializes citation inserts with deletion projection, including initially absent tombstones.
    for document_id in sorted(set(document_ids)):
        await db.execute(
            sql_text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"chat-document:{document_id}"},
        )


async def finish(
    sessions,
    message_id,
    question,
    user,
    trace_id,
    content,
    citations,
    hits,
    reason,
    usage,
    degraded,
    model,
    started,
    ttft,
):
    async with sessions() as db, db.begin():
        document_ids = [hit["document_id"] for hit in hits]
        await document_locks(db, document_ids)
        message = await db.scalar(select(Message).where(Message.id == message_id).with_for_update())
        if message is None or message.finish_reason is not None:
            return
        # Lock parent so DELETE and finalization have a deterministic order.
        parent = await db.scalar(select(Session).where(Session.id == message.session_id).with_for_update())
        if parent is None:
            return
        deleted = set(
            await db.scalars(
                select(DeletedDocument.document_id).where(DeletedDocument.document_id.in_(document_ids))
            )
        )
        message.content, message.finish_reason = content, reason
        message.model, message.degraded = model, degraded or bool(deleted)
        message.prompt_tokens = usage["prompt_tokens"]
        message.completion_tokens = usage["completion_tokens"]
        message.latency_ms, message.ttft_ms = int((monotonic() - started) * 1000), ttft
        for citation, hit in zip(citations, hits, strict=True):
            db.add(
                Citation(
                    message_id=message_id,
                    idx=citation["index"],
                    chunk_id=hit["chunk_id"],
                    document_id=hit["document_id"],
                    space_id=hit["space_id"],
                    payload=citation,
                    version_id=hit.get("version_id"),
                    heading_path=hit.get("heading_path", ""),
                    anchor=citation["anchor"],
                    page_from=hit.get("page_from"),
                    page_to=hit.get("page_to"),
                    score_rerank=hit.get("score_rerank"),
                    rank=hit.get("rank", citation["index"]),
                    deleted=hit["document_id"] in deleted,
                )
            )
        parent.updated_at = now()
        timestamp = now().isoformat()
        event_id = new_id()
        db.add(
            Outbox(
                id=event_id,
                event={
                    "specversion": "1.0",
                    "id": event_id,
                    "source": "chat",
                    "type": "chat.message.completed.v1",
                    "time": timestamp,
                    "datacontenttype": "application/json",
                    "subject": f"messages/{message_id}",
                    "correlationid": trace_id,
                    "data": {
                        "message_id": message_id,
                        "session_id": message.session_id,
                        "user_id": user.id,
                        "query": {
                            "sha256": hashlib.sha256(question.encode()).hexdigest(),
                            "chars": len(question),
                        },
                        "space_ids": message.space_ids,
                        "model": model,
                        "finish_reason": reason,
                        "citations_count": len(citations),
                        "usage": usage,
                        "latency_ms": message.latency_ms,
                        "ttft_ms": ttft,
                        "degraded": degraded,
                        "actor": {"type": "user", "id": user.id},
                        "occurred_at": timestamp,
                        "correlation_id": trace_id,
                    },
                },
            )
        )


async def answer(state, user, session, body, message_id, history, headers, trace_id, spaces, document_ids):
    started, ttft = monotonic(), None
    text, citations, hits = "", [], []
    usage = {"prompt_tokens": 0, "completion_tokens": 0}
    degraded, reason, saved = False, "error", False
    model = state.settings.model
    sanitizer = CitationFilter(0)
    try:
        async with asyncio.timeout(60):
            yield "meta", {"message_id": message_id, "session_id": session.id, "request_id": trace_id}
            search_body = {
                "query": body.content[:2000],
                "top_k": min(body.options.top_k, 6),
                "space_ids": spaces,
                "include_text": True,
                "filters": {"document_ids": document_ids} if document_ids is not None else {},
                "rerank": {"enabled": body.options.rerank, "threshold": 0.05, "top_n": 4},
            }
            if body.options.language:
                search_body["filters"]["language"] = body.options.language
            # The first retrieval gates ALL model calls, including rewrite.
            response = await state.retrieval.search(search_body, headers)
            hits = relevant(response)
            if hits and history:
                try:
                    query = await state.models.rewrite(body.content, history, headers, user.id)
                except Exception:
                    degraded = True
                    DEGRADED.labels("rewrite").inc()
                    log.warning("rewrite_failed", trace_id=trace_id)
                else:
                    search_body["query"] = query
                    response = await state.retrieval.search(search_body, headers)
                    hits = relevant(response)
            # Enforce locally known deletion tombstones before passing context to a model.
            async with state.sessions() as db:
                deleted = set(
                    await db.scalars(
                        select(DeletedDocument.document_id).where(
                            DeletedDocument.document_id.in_([hit["document_id"] for hit in hits])
                        )
                    )
                )
            hits = [hit for hit in hits if hit["document_id"] not in deleted]
            resolved = {}
            if hits:
                try:
                    resolved = await state.documents.resolve(
                        list(dict.fromkeys(h["document_id"] for h in hits)), headers
                    )
                    hits = [h for h in hits if resolved.get(h["document_id"], {}).get("accessible", False)]
                except Exception:
                    degraded = True
                    DEGRADED.labels("documents").inc()
                    log.warning("documents_resolve_failed", trace_id=trace_id)
            context, citations = make_context(hits, resolved)
            yield (
                "retrieval",
                {
                    "hits": len(hits),
                    "total_candidates": response.get("total_candidates", 0),
                    "timings": response.get("timings", {}),
                    "degraded": degraded,
                },
            )
            if not hits:
                reason = "no_answer"
                await finish(
                    state.sessions,
                    message_id,
                    body.content,
                    user,
                    trace_id,
                    text,
                    [],
                    [],
                    reason,
                    usage,
                    degraded,
                    model,
                    started,
                    ttft,
                )
                saved = True
                yield "no_answer", {"reason": "no_relevant_context", "suggestions": []}
                return
            sanitizer = CitationFilter(len(citations))
            messages = [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": f"Context:\n{context}\n\nQuestion:\n{body.content}"},
            ]
            reason = "stop"
            # Deadline includes HTTP headers and all role/empty frames preceding the first token.
            first_deadline = monotonic() + 20
            async with aclosing(state.models.stream(messages, body.options, headers, user.id)) as stream:
                while True:
                    try:
                        if ttft is None:
                            async with asyncio.timeout(max(0, first_deadline - monotonic())):
                                chunk = await anext(stream)
                        else:
                            chunk = await anext(stream)
                    except StopAsyncIteration:
                        break
                    if chunk.get("error"):
                        raise RuntimeError("Model stream returned an error")
                    if chunk.get("usage"):
                        usage = {k: int(chunk["usage"].get(k, 0)) for k in usage}
                    if chunk.get("model"):
                        model = chunk["model"]
                    if chunk.get("model_fallback_used"):
                        degraded = True
                    for choice in chunk.get("choices", []):
                        if choice.get("finish_reason") == "length":
                            reason = "length"
                        delta = choice.get("delta", {}).get("content") or ""
                        if delta:
                            if ttft is None:
                                ttft = int((monotonic() - started) * 1000)
                            clean = sanitizer.feed(delta)
                            if clean:
                                text += clean
                                yield "delta", {"text": clean}
            tail = sanitizer.feed("", final=True)
            if tail:
                text += tail
                yield "delta", {"text": tail}
            degraded |= bool(sanitizer.invalid) or not sanitizer.used
            if not text.strip():
                reason = "no_answer"
            await finish(
                state.sessions,
                message_id,
                body.content,
                user,
                trace_id,
                text,
                citations,
                hits,
                reason,
                usage,
                degraded,
                model,
                started,
                ttft,
            )
            saved = True
            for citation in citations:
                yield "citation", citation
            yield "usage", usage
            yield (
                "done",
                {
                    "message_id": message_id,
                    "finish_reason": reason,
                    "citations_count": len(citations),
                    "latency_ms": int((monotonic() - started) * 1000),
                    "ttft_ms": ttft,
                },
            )
    except (asyncio.CancelledError, GeneratorExit):
        log.info("chat_cancelled", cancelled=True, message_id=message_id, trace_id=trace_id)
        raise
    except Exception as exc:
        log.warning("chat_failed", error_type=type(exc).__name__, message_id=message_id, trace_id=trace_id)
        # No raw upstream body or question text enters logs or error events.
        yield (
            "error",
            {
                "code": "DEADLINE_EXCEEDED" if isinstance(exc, TimeoutError) else "UPSTREAM_ERROR",
                "detail": "Answer temporarily unavailable",
                "retryable": True,
            },
        )
    finally:
        if not saved:
            # Starlette cancels a whole task group on disconnect; shield the final DB transaction.
            with anyio.CancelScope(shield=True):
                await finish(
                    state.sessions,
                    message_id,
                    body.content,
                    user,
                    trace_id,
                    text,
                    citations,
                    hits,
                    "error",
                    usage,
                    True,
                    model,
                    started,
                    ttft,
                )
