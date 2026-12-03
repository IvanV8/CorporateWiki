from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

DocType = Literal["policy", "instruction", "regulation", "report", "other"]
Status = Literal["pending", "parsing", "chunking", "embedding", "ready", "failed", "archived", "deleted"]
Title = Annotated[str, Field(min_length=1, max_length=200)]
Tag = Annotated[str, Field(max_length=50)]
Tags = Annotated[list[Tag], Field(max_length=20)]


class UploadRequest(BaseModel):
    file_name: str = Field(max_length=255)
    mime: Literal[
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "text/markdown",
        "text/plain",
        "text/html",
    ]
    size_bytes: int = Field(ge=1, le=52_428_800)
    sha256: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def optional_hash_is_non_null(self):
        if "sha256" in self.model_fields_set and self.sha256 is None:
            raise ValueError("sha256 must be a string when supplied")
        return self


class CreateDocument(BaseModel):
    upload_id: str
    space_id: str
    title: Title
    doc_type: DocType
    tags: Tags = Field(default_factory=list)
    acl: list[str] = Field(default_factory=list)
    language: str = Field(default="ru", pattern="^[a-z]{2}(-[A-Z]{2})?$")
    change_summary: str = Field(default="", max_length=1000)
    department: str = Field(default="", max_length=100)
    folder_id: str | None = None

    @model_validator(mode="after")
    def folder_non_null(self):
        if "folder_id" in self.model_fields_set and self.folder_id is None:
            raise ValueError("folder_id must be a string when supplied")
        return self


class PatchDocument(BaseModel):
    title: Title | None = None
    space_id: str | None = None
    doc_type: DocType | None = None
    tags: Tags | None = None
    acl: list[str] | None = None
    department: str | None = Field(default=None, max_length=100)
    folder_id: str | None = None

    @model_validator(mode="after")
    def nonempty(self):
        if not self.model_fields_set or any(
            getattr(self, key) is None for key in self.model_fields_set if key != "folder_id"
        ):
            raise ValueError("At least one non-null metadata field is required")
        return self


class CreateFolder(BaseModel):
    space_id: str
    name: str = Field(min_length=1, max_length=100)
    parent_id: str | None = None

    @model_validator(mode="after")
    def parent_non_null(self):
        if "parent_id" in self.model_fields_set and self.parent_id is None:
            raise ValueError("parent_id must be a string when supplied")
        return self


class PatchFolder(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    parent_id: str | None = None

    @model_validator(mode="after")
    def nonempty(self):
        if not self.model_fields_set or ("name" in self.model_fields_set and self.name is None):
            raise ValueError("At least one folder field is required; name cannot be null")
        return self


class CreateVersion(BaseModel):
    upload_id: str
    change_summary: str = Field(default="", max_length=1000)


class BatchResolve(BaseModel):
    document_ids: list[str] = Field(max_length=100)


class TocNode(BaseModel):
    title: str
    level: int = Field(ge=1, le=6)
    anchor: str
    children: list["TocNode"] = Field(default_factory=list)


class ChunkAnchor(BaseModel):
    chunk_id: str
    heading_path: str
    anchor: str
    page_from: int | None = None
    page_to: int | None = None
    char_start: int | None = None
    char_end: int | None = None


class ParsedContent(BaseModel):
    markdown: str
    toc: list[TocNode]
    chunk_anchors: list[ChunkAnchor]
    page_count: int = Field(ge=0)
