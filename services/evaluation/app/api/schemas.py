from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.scoring import Status, Verdict

Score = Annotated[float, Field(ge=0, le=1)]


class CreateRunRequest(BaseModel):
    dataset_id: str
    baseline_model: str = Field(examples=["Qwen/Qwen2.5-7B-Instruct"])
    candidate_model: str = Field(examples=["qwen2.5-7b-qlora-v1"])
    sample_size: int = Field(default=200, ge=1, le=1000, strict=True)
    note: str = Field(default="", max_length=1000)


class Progress(BaseModel):
    completed: int = Field(ge=0)
    total: int = Field(ge=0)
    current_question: str | None = None


class Metrics(BaseModel):
    accuracy: Score | None = None
    groundedness: Score | None = None
    citation_quality: Score | None = None
    baseline_accuracy: Score | None = None
    baseline_groundedness: Score | None = None


class Run(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    dataset_id: str
    dataset_version: int
    baseline_model: str
    candidate_model: str
    status: Status
    progress: Progress
    metrics: Metrics
    mock: Literal[True] = True
    error: str | None = None
    created_by: str
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class RunPage(BaseModel):
    items: list[Run]
    next_cursor: str | None = None


class ResultCase(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    run_id: str
    question: str
    expected: str
    baseline_answer: str
    candidate_answer: str
    verdict: Verdict
    baseline_ok: bool
    candidate_ok: bool
    source_document: str | None = None
    created_at: datetime


class ResultPage(BaseModel):
    items: list[ResultCase]
    next_cursor: str | None = None


class ModelInfo(BaseModel):
    id: str
    label: str
    kind: Literal["base", "adapter"]


class MetricInfo(BaseModel):
    id: str
    label: str
    description: str


class EvalMeta(BaseModel):
    models: list[ModelInfo]
    metrics: list[MetricInfo]


class ProblemResponse(BaseModel):
    type: str
    title: str
    status: int
    code: str
    detail: str
    trace_id: str
