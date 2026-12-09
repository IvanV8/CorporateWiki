from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic.json_schema import SkipJsonSchema

ModelKind = Literal["base", "adapter"]
ModelStatus = Literal["registered", "evaluated", "deployed", "retired"]
Score = Annotated[float, Field(ge=0, le=1, strict=True)]
OptionalText = str | SkipJsonSchema[None]


def request_text(value: str | None) -> str:
    if value is None or "\x00" in value:
        raise ValueError("Text must be a non-null string without NUL characters")
    return value


class ModelMetrics(BaseModel):
    accuracy: Score | None = None
    groundedness: Score | None = None
    citation_quality: Score | None = None


class RegisterModelRequest(BaseModel):
    alias: str = Field(min_length=1, max_length=100, json_schema_extra={"default": "consultant"})
    kind: ModelKind
    base_model: str = Field(max_length=200)
    version: int = Field(ge=1)
    artifact_uri: OptionalText = Field(default=None, max_length=500)
    dataset_id: OptionalText = None
    evaluation_id: OptionalText = None
    metrics: ModelMetrics | SkipJsonSchema[None] = None

    validate_text = field_validator("alias", "base_model", "artifact_uri", "dataset_id", "evaluation_id")(
        request_text
    )

    @field_validator("version", mode="before")
    @classmethod
    def integer_version(cls, value):
        if type(value) not in (int, float):
            raise ValueError("Version must be an integer")
        return value

    @field_validator("metrics")
    @classmethod
    def metrics_object(cls, value):
        if value is None:
            raise ValueError("Metrics must be omitted or an object")
        return value


class DeployModelRequest(BaseModel):
    note: OptionalText = Field(default=None, max_length=500)

    validate_text = field_validator("note")(request_text)


class RollbackRequest(BaseModel):
    alias: str = Field(min_length=1, max_length=100)
    to_version_id: OptionalText = None

    validate_text = field_validator("alias", "to_version_id")(request_text)


class ModelVersion(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    alias: str
    kind: ModelKind
    base_model: str
    version: int = Field(ge=1)
    status: ModelStatus
    artifact_uri: str | None = None
    dataset_id: str | None = None
    evaluation_id: str | None = None
    metrics: ModelMetrics = Field(default_factory=ModelMetrics)
    created_by: OptionalText = None
    created_at: datetime
    deployed_at: datetime | None = None
    retired_at: datetime | None = None


class ModelPage(BaseModel):
    items: list[ModelVersion]
    next_cursor: str | None = None


class ActiveDeployment(BaseModel):
    alias: str
    model_version_id: str
    version: int
    base_model: str
    kind: ModelKind | SkipJsonSchema[None] = None
    evaluation_id: str | None = None
    metrics: ModelMetrics = Field(default_factory=ModelMetrics)
    deployed_at: datetime
    deployed_by: OptionalText = None


class ActiveList(BaseModel):
    items: list[ActiveDeployment]


class Deployment(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    alias: str
    model_version_id: str
    action: Literal["deploy", "rollback"]
    previous_version_id: str | None = None
    actor: OptionalText = None
    note: str | None = None
    created_at: datetime


class DeploymentPage(BaseModel):
    items: list[Deployment]
    next_cursor: str | None = None


class RegistryMeta(BaseModel):
    aliases: list[str]
    base_models: list[str]
    statuses: list[str]


class ProblemResponse(BaseModel):
    type: str
    title: str
    status: int
    code: OptionalText = None
    detail: OptionalText = None
    trace_id: OptionalText = None
