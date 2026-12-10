from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from app.api.auth import Principal, authenticate
from app.api.schemas import (
    CreateSessionRequest,
    FeedbackRequest,
    MessagePage,
    SendMessageRequest,
    SessionPage,
    SessionResponse,
)
from app.api.streaming import sse
from app.db.models import Feedback, Idempotency, Message, Session, new_id, now
from app.db.repository import (
    encode_cursor,
    get_session,
    idempotency,
    message_scope,
    message_view,
    paginate,
    session_scope,
    session_view,
)
from app.domain.errors import Problem
from app.domain.orchestrator import answer

router = APIRouter()
User = Annotated[Principal, Depends(authenticate)]
Key = Annotated[UUID, Header(alias="Idempotency-Key")]
Limit = Annotated[int, Query(ge=1, le=100)]


def forwarded(request):
    headers = {"X-Trace-Id": request.state.trace_id}
    token = request.headers.get("X-Act-Token")
    if not token:
        authorization = request.headers.get("Authorization", "")
        if authorization.startswith("Bearer "):
            token = authorization[7:]
    if token:
        headers["X-Act-Token"] = token
    if request.app.state.settings.auth_dev_mode and request.headers.get("X-Dev-User"):
        headers["X-Dev-User"] = request.headers["X-Dev-User"]
    return headers


def restrict_scope(requested, allowed):
    if requested is None:
        return sorted(set(allowed))
    if not set(requested).issubset(allowed):
        raise Problem(403, "SPACE_FORBIDDEN")
    return sorted(set(requested))


@router.get(
    "/v1/sessions",
    operation_id="chat.listSessions",
    response_model=SessionPage,
    response_model_exclude_none=True,
)
async def list_sessions(request: Request, user: User, cursor: str | None = None, limit: Limit = 20):
    async with request.app.state.sessions() as db:
        conditions = session_scope(user)
        query = paginate(
            select(Session).where(*conditions), Session.updated_at, Session.id, cursor, limit, descending=True
        )
        rows = list(await db.scalars(query))
        result = {"items": [await session_view(db, item, user) for item in rows[:limit]]}
        if len(rows) > limit:
            result["next_cursor"] = encode_cursor(rows[limit - 1].updated_at, rows[limit - 1].id)
        return result


@router.post(
    "/v1/sessions",
    operation_id="chat.createSession",
    status_code=201,
    response_model=SessionResponse,
    response_model_exclude_none=True,
)
async def create_session(body: CreateSessionRequest, request: Request, user: User, key: Key):
    spaces = restrict_scope(body.space_ids, user.spaces)
    async with request.app.state.sessions() as db, db.begin():
        scope = f"{user.id}:sessions"
        previous, digest = await idempotency(db, scope, str(key), body.model_dump())
        if previous:
            item = await get_session(db, user, previous.response["id"])
            return await session_view(db, item, user)
        if body.attached_document_id:
            try:
                refs = await request.app.state.documents.resolve(
                    [body.attached_document_id], forwarded(request)
                )
            except Exception as exc:
                raise Problem(503, "DOCUMENTS_UNAVAILABLE") from exc
            ref = refs.get(body.attached_document_id, {})
            if not ref.get("accessible") or (ref.get("space_id") and ref["space_id"] not in spaces):
                raise Problem(404, "DOCUMENT_NOT_FOUND")
        item = Session(
            id=new_id(),
            user_id=user.id,
            title=body.title,
            space_ids=spaces,
            attached_document_id=body.attached_document_id,
        )
        db.add(item)
        await db.flush()
        result = await session_view(db, item, user)
        db.add(Idempotency(scope=scope, key=str(key), request_hash=digest, response={"id": item.id}))
        return result


@router.get(
    "/v1/sessions/{sessionId}",
    operation_id="chat.getSession",
    response_model=SessionResponse,
    response_model_exclude_none=True,
)
async def read_session(sessionId: str, request: Request, user: User):
    async with request.app.state.sessions() as db:
        return await session_view(db, await get_session(db, user, sessionId), user)


@router.delete("/v1/sessions/{sessionId}", operation_id="chat.deleteSession", status_code=204)
async def delete_session(sessionId: str, request: Request, user: User):
    async with request.app.state.sessions() as db, db.begin():
        await get_session(db, user, sessionId, lock=True)
        pending = await db.scalar(
            select(Message.id).where(
                Message.session_id == sessionId, Message.role == "assistant", Message.finish_reason.is_(None)
            )
        )
        if pending:
            raise Problem(409, "SESSION_BUSY")
        conditions = [Session.id == sessionId, *session_scope(user)]
        await db.execute(delete(Session).where(*conditions))
    return Response(status_code=204)


@router.get(
    "/v1/sessions/{sessionId}/messages",
    operation_id="chat.listMessages",
    response_model=MessagePage,
    response_model_exclude_none=True,
)
async def list_messages(
    sessionId: str, request: Request, user: User, cursor: str | None = None, limit: Limit = 20
):
    async with request.app.state.sessions() as db:
        await get_session(db, user, sessionId)
        conditions = [Message.session_id == sessionId, *session_scope(user), *message_scope(user)]
        query = paginate(
            select(Message).join(Session).where(*conditions), Message.created_at, Message.id, cursor, limit
        )
        rows = list(await db.scalars(query))
        result = {"items": [await message_view(db, item, user) for item in rows[:limit]]}
        if len(rows) > limit:
            result["next_cursor"] = encode_cursor(rows[limit - 1].created_at, rows[limit - 1].id)
        return result


async def replay(item, trace_id):
    yield "meta", {"message_id": item["id"], "session_id": item["session_id"], "request_id": trace_id}
    yield "retrieval", {"hits": len(item["citations"]), "timings": {}, "degraded": item["degraded"]}
    if item["finish_reason"] == "no_answer":
        yield "no_answer", {"reason": "no_relevant_context", "suggestions": []}
        return
    if item["content"]:
        yield "delta", {"text": item["content"]}
    for citation in item["citations"]:
        yield "citation", citation
    if item["finish_reason"] == "error":
        yield (
            "error",
            {"code": "PREVIOUS_ATTEMPT_FAILED", "detail": "Previous attempt failed", "retryable": True},
        )
        return
    yield "usage", {key: item["usage"][key] for key in ("prompt_tokens", "completion_tokens")}
    yield (
        "done",
        {
            "message_id": item["id"],
            "finish_reason": item["finish_reason"],
            "citations_count": len(item["citations"]),
        },
    )


@router.post(
    "/v1/sessions/{sessionId}/messages",
    operation_id="chat.sendMessage",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
)
async def send_message(sessionId: str, body: SendMessageRequest, request: Request, user: User, key: Key):
    state = request.app.state
    async with state.sessions() as db, db.begin():
        scope = f"{user.id}:messages:{sessionId}"
        previous, digest = await idempotency(db, scope, str(key), body.model_dump())
        session = await get_session(db, user, sessionId, lock=True)
        if previous:
            conditions = [
                Message.id == previous.response["id"],
                Message.session_id == sessionId,
                *session_scope(user),
                *message_scope(user),
            ]
            item = await db.scalar(select(Message).join(Session).where(*conditions))
            if item is None:
                raise Problem(404, "MESSAGE_NOT_FOUND")
            if item.finish_reason is None:
                raise Problem(409, "MESSAGE_IN_PROGRESS")
            source = replay(await message_view(db, item, user), request.state.trace_id)
        else:
            spaces = restrict_scope(body.options.space_ids, session.space_ids)
            if not spaces:
                raise Problem(403, "SPACE_FORBIDDEN")
            documents = body.options.document_ids
            if session.attached_document_id:
                if documents is not None and session.attached_document_id not in documents:
                    raise Problem(403, "DOCUMENT_SCOPE_FORBIDDEN")
                documents = [session.attached_document_id]
            pending = await db.scalar(
                select(Message.id).where(
                    Message.session_id == sessionId,
                    Message.role == "assistant",
                    Message.finish_reason.is_(None),
                )
            )
            if pending:
                raise Problem(409, "SESSION_BUSY")
            conditions = [Message.session_id == sessionId, *session_scope(user), *message_scope(user)]
            rows = list(
                await db.scalars(
                    select(Message)
                    .join(Session)
                    .where(*conditions)
                    .order_by(Message.created_at.desc(), Message.id.desc())
                    .limit(3)
                )
            )
            history = [{"role": item.role, "content": item.content} for item in reversed(rows)]
            message_id = new_id()
            db.add(Message(session_id=sessionId, role="user", content=body.content, space_ids=spaces))
            db.add(Message(id=message_id, session_id=sessionId, role="assistant", space_ids=spaces))
            db.add(Idempotency(scope=scope, key=str(key), request_hash=digest, response={"id": message_id}))
            session.updated_at = now()
            source = answer(
                state,
                user,
                session,
                body,
                message_id,
                history,
                forwarded(request),
                request.state.trace_id,
                spaces,
                documents,
            )
    return StreamingResponse(
        sse(source),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@router.post("/v1/messages/{messageId}/feedback", operation_id="chat.submitFeedback", status_code=204)
async def feedback(messageId: str, body: FeedbackRequest, request: Request, user: User):
    async with request.app.state.sessions() as db, db.begin():
        conditions = [
            Message.id == messageId,
            Message.role == "assistant",
            *session_scope(user),
            *message_scope(user),
        ]
        item = await db.scalar(select(Message).join(Session).where(*conditions))
        if item is None:
            raise Problem(404, "MESSAGE_NOT_FOUND")
        await db.execute(
            insert(Feedback)
            .values(message_id=messageId, user_id=user.id, **body.model_dump())
            .on_conflict_do_update(
                index_elements=[Feedback.message_id, Feedback.user_id],
                set_={**body.model_dump(), "created_at": now()},
            )
        )
    return Response(status_code=204)
