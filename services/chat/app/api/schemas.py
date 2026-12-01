from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class CreateSessionRequest(BaseModel):
    title: str = Field(default="", max_length=200)
    space_ids: list[str] | None = None
    attached_document_id: str | None = None


class Options(BaseModel):
    top_k: int = Field(default=6, ge=1, le=20)
    space_ids: list[str] | None = None
    document_ids: list[str] | None = None
    temperature: float = Field(default=0.1, ge=0, le=1)
    max_tokens: int = Field(default=1200, ge=64, le=4096)
    language: str | None = None
    rerank: bool = True
    include_debug: bool = False


class SendMessageRequest(BaseModel):
    content: str = Field(min_length=1, max_length=8000)
    stream: bool = True
    options: Options = Field(default_factory=Options)


class FeedbackRequest(BaseModel):
    rating: Literal["up", "down"]
    comment: str | None = Field(default=None, max_length=1000)
    citation_ids: list[str] = Field(default_factory=list)


class SessionResponse(BaseModel):
    id: str
    user_id: str
    title: str | None = None
    space_ids: list[str] | None = None
    created_at: datetime
    updated_at: datetime
    message_count: int


class CitationResponse(BaseModel):
    index: int = Field(ge=1)
    document_id: str
    title: str
    anchor: str
    version_id: str | None = None
    slug: str | None = None
    space_id: str | None = None
    heading_path: str | None = None
    page_from: int | None = None
    page_to: int | None = None
    score_rerank: float | None = None


class UsageResponse(BaseModel):
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_ms: int | None = None


class MessageResponse(BaseModel):
    id: str
    session_id: str
    role: Literal["user", "assistant"]
    content: str
    created_at: datetime
    citations: list[CitationResponse] | None = None
    finish_reason: Literal["stop", "length", "no_answer", "error"] | None = None
    usage: UsageResponse | None = None
    degraded: bool | None = None


class SessionPage(BaseModel):
    items: list[SessionResponse]
    next_cursor: str | None = None


class MessagePage(BaseModel):
    items: list[MessageResponse]
    next_cursor: str | None = None
