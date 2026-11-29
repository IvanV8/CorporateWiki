"""Pilot API with transactional SQLite storage."""

import base64
import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException

from app.config import Settings
from app.db import connect, initialize


class Problem(Exception):
    def __init__(self, status: int, code: str, detail: str = ""):
        self.status, self.code, self.detail = status, code, detail


class CreateEchoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=500)
    space_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]*$")


class Echo(BaseModel):
    id: str
    message: str
    space_id: str
    status: Literal["queued", "done"]
    created_at: datetime


class EchoPage(BaseModel):
    items: list[Echo]
    next_cursor: str | None = None


@dataclass(frozen=True)
class Actor:
    id: str
    spaces: tuple[str, ...]


def ulid() -> str:
    value = (int(time.time() * 1000) << 80) | secrets.randbits(80)
    alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    return "".join(alphabet[(value >> shift) & 31] for shift in range(125, -1, -5))


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def encode_cursor(row) -> str:
    data = json.dumps([row["created_at"], row["id"]]).encode()
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[str, str]:
    try:
        data = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
        value = json.loads(data)
        if not isinstance(value, list) or len(value) != 2 or not all(isinstance(v, str) for v in value):
            raise ValueError
        datetime.fromisoformat(value[0])
        if len(value[1]) != 26 or any(c not in "0123456789ABCDEFGHJKMNPQRSTVWXYZ" for c in value[1]):
            raise ValueError
        return tuple(value)
    except (ValueError, TypeError, UnicodeError) as exc:
        raise Problem(422, "VALIDATION_ERROR", "Invalid cursor") from exc


def scope(actor: Actor) -> tuple[str, tuple[str, ...]]:
    return "space_id IN (" + ",".join("?" for _ in actor.spaces) + ")", actor.spaces


def visible(connection, echo_id: str, actor: Actor):
    clause, spaces = scope(actor)
    # scope() builds only placeholders; all values remain bound parameters.
    row = connection.execute(
        f"SELECT * FROM echoes WHERE id = ? AND {clause}",  # noqa: S608
        (echo_id, *spaces),
    ).fetchone()
    if row is None:
        raise Problem(404, "ECHO_NOT_FOUND")
    return row


def require_live(row) -> None:
    if row["deleted_at"] is not None:
        raise Problem(410, "ECHO_DELETED")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        initialize(settings.pilot_db)
        yield

    application = FastAPI(title="Pilot Service API", version="1.0.0", lifespan=lifespan,
                          docs_url=None, redoc_url=None)
    dev_user = APIKeyHeader(name="X-Dev-User", scheme_name="devUser", auto_error=False)

    def authenticate(header: Annotated[str | None, Depends(dev_user)]) -> Actor:
        if not settings.auth_dev_mode or not header:
            raise Problem(401, "VALIDATION_ERROR", "Dev authentication required")
        parts = header.split(":")
        if len(parts) != 3 or not parts[0].strip() or not parts[1].strip():
            raise Problem(401, "VALIDATION_ERROR", "Malformed X-Dev-User")
        return Actor(parts[0], tuple(s.strip() for s in parts[2].split(",") if s.strip()))

    User = Annotated[Actor, Depends(authenticate)]

    @application.exception_handler(Problem)
    async def problem_handler(request: Request, exc: Problem):
        return JSONResponse(status_code=exc.status, media_type="application/problem+json", content={
            "type": f"https://errors.internal/{exc.code.lower()}",
            "title": HTTPStatus(exc.status).phrase, "status": exc.status,
            "code": exc.code, "detail": exc.detail,
        })

    @application.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError):
        return await problem_handler(request, Problem(422, "VALIDATION_ERROR", "Invalid request"))

    @application.exception_handler(sqlite3.Error)
    async def storage_handler(request: Request, exc: sqlite3.Error):
        return await problem_handler(request, Problem(503, "STORAGE_UNAVAILABLE"))

    @application.exception_handler(HTTPException)
    async def http_handler(request: Request, exc: HTTPException):
        return await problem_handler(request, Problem(exc.status_code, "VALIDATION_ERROR", str(exc.detail)))

    @application.get("/healthz", operation_id="pilot.healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/readyz", operation_id="pilot.readyz")
    def readyz() -> dict[str, str]:
        connection = sqlite3.connect(Path(settings.pilot_db).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            connection.execute("SELECT id FROM echoes LIMIT 1").fetchall()
            connection.execute("SELECT actor FROM idempotency LIMIT 1").fetchall()
        finally:
            connection.close()
        return {"status": "ready"}

    @application.post("/v1/echo", operation_id="pilot.createEcho", status_code=201, response_model=Echo)
    async def create_echo(body: CreateEchoRequest, request: Request, response: Response, actor: User,
                          key: Annotated[str | None, Header(alias="Idempotency-Key")] = None):
        if key is None:
            raise Problem(422, "MISSING_IDEMPOTENCY_KEY")
        try:
            UUID(key)
        except ValueError as exc:
            raise Problem(422, "VALIDATION_ERROR", "Idempotency-Key must be UUID") from exc
        if body.space_id not in actor.spaces:
            raise Problem(404, "ECHO_NOT_FOUND")
        request_hash = hashlib.sha256(await request.body()).hexdigest()
        # BEGIN IMMEDIATE serializes the lookup and both inserts across workers.
        with connect(settings.pilot_db) as connection:
            connection.execute("BEGIN IMMEDIATE")
            previous = connection.execute(
                "SELECT * FROM idempotency WHERE actor=? AND key=?", (actor.id, key)
            ).fetchone()
            if previous:
                if previous["request_hash"] != request_hash:
                    raise Problem(422, "IDEMPOTENCY_KEY_REUSED")
                row = visible(connection, previous["echo_id"], actor)
                response.headers["Idempotency-Replayed"] = "true"
                return dict(row)
            echo_id, created_at = ulid(), utc_now()
            connection.execute("INSERT INTO echoes(id,message,space_id,created_at) VALUES(?,?,?,?)",
                               (echo_id, body.message, body.space_id, created_at))
            connection.execute("INSERT INTO idempotency VALUES(?,?,?,?,?)",
                               (actor.id, key, request_hash, echo_id, created_at))
            response.headers["Idempotency-Replayed"] = "false"
            return dict(visible(connection, echo_id, actor))

    @application.get("/v1/echo", operation_id="pilot.listEchoes", response_model=EchoPage)
    def list_echoes(actor: User, limit: Annotated[int, Query(ge=1, le=100)] = 20, cursor: str | None = None):
        clause, spaces = scope(actor)
        params: list = list(spaces)
        if cursor is not None:
            created_at, echo_id = decode_cursor(cursor)
            clause += " AND (created_at, id) < (?, ?)"
            params.extend([created_at, echo_id])
        with connect(settings.pilot_db) as connection:
            # clause contains only fixed SQL and placeholders; values are bound below.
            rows = connection.execute(
                f"SELECT * FROM echoes WHERE {clause} AND deleted_at IS NULL "  # noqa: S608
                "ORDER BY created_at DESC, id DESC LIMIT ?",
                (*params, limit + 1),
            ).fetchall()
        return {"items": [dict(row) for row in rows[:limit]],
                "next_cursor": encode_cursor(rows[limit - 1]) if len(rows) > limit else None}

    @application.get("/v1/echo/{echoId}", operation_id="pilot.getEcho", response_model=Echo)
    def get_echo(echoId: str, actor: User):
        with connect(settings.pilot_db) as connection:
            row = visible(connection, echoId, actor)
            require_live(row)
            return dict(row)

    @application.delete("/v1/echo/{echoId}", operation_id="pilot.deleteEcho", status_code=204)
    def delete_echo(echoId: str, actor: User):
        with connect(settings.pilot_db) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = visible(connection, echoId, actor)
            require_live(row)
            clause, spaces = scope(actor)
            # scope() builds only placeholders; all values remain bound parameters.
            connection.execute(
                f"UPDATE echoes SET deleted_at=? WHERE id=? AND {clause}",  # noqa: S608
                (utc_now(), echoId, *spaces),
            )
        return Response(status_code=204)

    return application


app = create_app()
