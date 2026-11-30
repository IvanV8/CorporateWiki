from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


class Model(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    @model_validator(mode="before")
    @classmethod
    def reject_explicit_null(cls, value):
        # Optional OpenAPI properties may be absent, but their types do not include null.
        if isinstance(value, dict):
            for name, item in value.items():
                if name in cls.model_fields and item is None:
                    raise ValueError(f"{name} may not be null")
        return value


class Filters(Model):
    document_ids: list[str] | None = Field(default=None, max_length=200)
    doc_type: list[str] | None = None
    updated_after: AwareDatetime | None = None
    language: str | None = None


class Rerank(Model):
    enabled: bool = True
    top_n: int = Field(default=30, ge=1, le=100)
    threshold: float | None = Field(default=None, ge=0, le=1)


class Neighbors(Model):
    enabled: bool = True
    window: int = Field(default=1, ge=0, le=2)


class SearchRequest(Model):
    query: str = Field(min_length=1, max_length=2000)
    mode: Literal["hybrid", "vector", "lexical"] = "hybrid"
    top_k: int = Field(default=6, ge=1, le=50)
    space_ids: list[str] | None = None
    filters: Filters = Field(default_factory=Filters)
    rerank: Rerank = Field(default_factory=Rerank)
    vector_candidates: int = Field(default=50, ge=10, le=200)
    lexical_candidates: int = Field(default=50, ge=10, le=200)
    expand_neighbors: Neighbors = Field(default_factory=Neighbors)
    max_chunks_per_document: int = Field(default=3, ge=1, le=10)
    include_text: bool = True
    cache: bool = True


class PlaygroundRequest(SearchRequest):
    explain: bool = True
    cache: bool = False


class CreateNamespace(Model):
    space_id: str
    generation: str
    mode: Literal["staging", "live"] = "staging"


class Swap(Model):
    alias: str
    retain_previous_minutes: int = Field(default=10, ge=0, le=1440)


class DeleteChunks(Model):
    document_id: str
    version_id: str | None = None


class ReindexHint(Model):
    document_id: str
    space_id: str | None = None
    acl: list[str] | None = None


class ChunkInput(Model):
    chunk_id: str
    document_id: str
    version_id: str
    space_id: str
    acl: list[str] = Field(default_factory=list)
    ordinal: int = Field(ge=0)
    heading_path: str
    text: str = Field(max_length=20000)
    token_count: int | None = None
    anchor: str
    page_from: int | None = None
    page_to: int | None = None
    char_start: int | None = None
    char_end: int | None = None
    content_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    embedding: list[Annotated[float, Field(allow_inf_nan=False)]] | None = Field(
        default=None, min_length=256, max_length=4096
    )


class BatchUpsert(Model):
    embedding_model: str
    chunks: list[ChunkInput] = Field(max_length=500)
