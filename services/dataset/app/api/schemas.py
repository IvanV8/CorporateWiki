from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.domain.errors import DatasetError

DatasetStatus = Literal["draft", "ready", "archived"]
ExampleStatus = Literal["draft", "pending", "approved", "rejected"]
ImportFormat = Literal["csv", "xlsx", "jsonl"]


def validate_text(value: str) -> str:
    if "\x00" in value:
        raise ValueError("Text cannot contain a NUL character")
    value.encode("utf-8")
    return value


Text = Annotated[str, AfterValidator(validate_text)]
DatasetName = Annotated[Text, Field(min_length=1, max_length=200)]
Description = Annotated[Text, Field(max_length=2000)]
Question = Annotated[Text, Field(min_length=1, max_length=2000)]
Answer = Annotated[Text, Field(min_length=1, max_length=8000)]
BadAnswer = Annotated[Text, Field(max_length=8000)]
SourceDocument = Annotated[Text, Field(max_length=300)]
SourceVersion = Annotated[Text, Field(max_length=50)]
SourceURL = Annotated[Text, Field(max_length=500)]
Label = Annotated[Text, Field(max_length=100)]


class CreateDatasetRequest(BaseModel):
    name: DatasetName
    description: Description = ""


class PatchRequest(BaseModel):
    model_config = ConfigDict(json_schema_extra={"minProperties": 1})

    @model_validator(mode="after")
    def validate_changes(self):
        if not self.model_fields_set or any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("Provide at least one field to update and omit null fields")
        return self


class UpdateDatasetRequest(PatchRequest):
    name: DatasetName | None = None
    description: Description | None = None
    status: DatasetStatus | None = None


class ExampleMetadata(BaseModel):
    bad_answer: BadAnswer | None = None
    source_document: SourceDocument | None = None
    source_version: SourceVersion | None = None
    source_url: SourceURL | None = None
    category: Label | None = None
    department: Label | None = None


class CreateExampleRequest(ExampleMetadata):
    question: Question
    reference_answer: Answer

    @model_validator(mode="after")
    def validate_metadata(self):
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("Omit null fields")
        return self


class UpdateExampleRequest(PatchRequest, ExampleMetadata):
    question: Question | None = None
    reference_answer: Answer | None = None
    status: ExampleStatus | None = None


class Dataset(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str
    status: DatasetStatus
    version: int
    examples_total: int
    examples_pending: int
    examples_approved: int
    created_by: str
    created_at: datetime
    updated_at: datetime


class Example(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    dataset_id: UUID
    question: str
    reference_answer: str
    bad_answer: str | None = None
    source_document: str | None = None
    source_version: str | None = None
    source_url: str | None = None
    category: str | None = None
    department: str | None = None
    author: str
    status: ExampleStatus
    reviewed_by: str | None = None
    reviewed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class DatasetPage(BaseModel):
    items: list[Dataset]
    next_cursor: str | None = None


class ExamplePage(BaseModel):
    items: list[Example]
    next_cursor: str | None = None


class ImportRequest(BaseModel):
    format: ImportFormat
    content_base64: str = Field(max_length=14_000_000, json_schema_extra={"contentEncoding": "base64"})
    mapping: dict[str, str] = Field(default_factory=dict)

    @field_validator("content_base64", mode="before")
    @classmethod
    def validate_encoded_size(cls, value):
        if isinstance(value, str) and len(value) > 14_000_000:
            raise DatasetError(422, "IMPORT_TOO_LARGE", "The base64 input exceeds 14,000,000 characters")
        return value


class ImportPreview(BaseModel):
    columns: list[str]
    total_rows: int
    sample: list[dict[str, object]]
    suggested_mapping: dict[str, str]


class ImportRowError(BaseModel):
    row: int
    message: str


class ImportResult(BaseModel):
    created: int
    skipped: int
    errors: list[ImportRowError]
