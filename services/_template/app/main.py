"""Точка входа сервиса.

Шаблон намеренно минимален: роутеры, healthcheck и единый формат ошибок.
Скопируй каталог в services/<name> и добавь свои модули по структуре из AGENTS.md.
"""

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.config import get_settings

settings = get_settings()

logging.basicConfig(level=settings.log_level)
logger = logging.getLogger(settings.service_name)

app = FastAPI(
    title=settings.service_name,
    version="1.0.0",
    docs_url="/docs",
    openapi_url="/openapi.json",
)


def problem(
    status: int,
    code: str,
    title: str,
    detail: str = "",
    trace_id: str | None = None,
) -> dict[str, Any]:
    """Тело ошибки по RFC 7807 (см. contracts/CONVENTIONS.md §1.1)."""
    body: dict[str, Any] = {
        "type": f"https://errors.internal/{code.lower()}",
        "title": title,
        "status": status,
        "code": code,
    }
    if detail:
        body["detail"] = detail
    if trace_id:
        body["trace_id"] = trace_id
    return body


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled error", extra={"path": request.url.path})
    return JSONResponse(
        status_code=500,
        content=problem(500, "INTERNAL_ERROR", "Internal error"),
        media_type="application/problem+json",
    )


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz() -> dict[str, str]:
    # Замени на реальную проверку зависимостей: SELECT 1, ping Redis, NATS.
    return {"status": "ready"}
