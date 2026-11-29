from typing import Annotated, Literal

from pydantic import BaseModel, Field


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


class Fallback(BaseModel):
    enabled: bool = True
    models: list[str] = Field(default_factory=list)


class ResponseFormat(BaseModel):
    type: Literal["text", "json_object"] | None = None


class ChatRequest(BaseModel):
    model: str
    messages: list[ChatMessage] = Field(min_length=1, max_length=50)
    temperature: float = Field(default=0.1, ge=0, le=2)
    top_p: float = Field(default=0.9, ge=0, le=1)
    max_tokens: int = Field(default=1200, ge=1, le=4096)
    stop: list[str] | None = Field(default=None, max_length=4)
    stream: bool = False
    seed: int | None = None
    response_format: ResponseFormat | None = None
    user: str | None = None
    fallback: Fallback = Field(default_factory=Fallback)


class EmbeddingsRequest(BaseModel):
    model: str
    input: str | Annotated[list[str], Field(max_length=128)]
    normalize: bool = True
    truncate: bool = True


class Document(BaseModel):
    id: str
    text: str = Field(max_length=8000)


class RerankRequest(BaseModel):
    model: str
    query: str
    documents: list[Document] = Field(min_length=1, max_length=100)
    top_n: int | None = Field(default=None, ge=1, le=100)
    return_documents: bool = False
