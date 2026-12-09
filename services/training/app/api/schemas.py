from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.jobs import Method, Status


class Hyperparams(BaseModel):
    learning_rate: float = Field(default=0.0002, ge=0.000001, le=0.01, strict=True)
    epochs: int = Field(default=3, ge=1, le=20, strict=True)
    batch_size: int = Field(default=1, ge=1, le=16, strict=True)
    lora_r: int = Field(default=16, ge=4, le=128, strict=True)
    max_seq_length: int = Field(default=512, ge=128, le=4096, strict=True)
    gradient_checkpointing: bool = Field(default=True, strict=True)


class CreateJobRequest(BaseModel):
    dataset_id: str
    base_model: str = Field(examples=["Qwen/Qwen2.5-7B-Instruct"])
    method: Method
    hyperparams: Hyperparams = Field(default_factory=Hyperparams)
    note: str = Field(default="", max_length=1000)


class Progress(BaseModel):
    step: int = Field(ge=0)
    total_steps: int = Field(ge=0)
    epoch: float = Field(ge=0)
    loss: float | None = None
    val_loss: float | None = None
    gpu_mem_gb: float | None = None


class ProgressRequest(Progress):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)

    epoch: float = Field(default=0, ge=0)
    message: str = Field(default="", max_length=500)


class FinishRequest(BaseModel):
    model_config = ConfigDict(strict=True)

    status: Literal["succeeded", "failed"]
    artifact_uri: str = Field(default="", max_length=500)
    error: str = Field(default="", max_length=2000)
    examples_trained: int = Field(default=0, ge=0)


class LogEntry(BaseModel):
    at: datetime
    level: Literal["info", "warn", "error"]
    message: str


class Job(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    dataset_id: str
    dataset_version: int
    base_model: str
    method: Method
    status: Status
    progress: Progress
    hyperparams: Hyperparams
    examples_used: int
    artifact_uri: str | None = None
    mock: bool
    error: str | None = None
    created_by: str
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    log: list[LogEntry]


class TrainingExample(BaseModel):
    question: str
    reference_answer: str
    source_document: str | None = None
    source_version: str | None = None
    category: str | None = None
    department: str | None = None


class ClaimResponse(BaseModel):
    job: Job
    examples: list[TrainingExample]


class JobPage(BaseModel):
    items: list[Job]
    next_cursor: str | None = None


class BaseModelInfo(BaseModel):
    id: str
    label: str
    params_b: float
    recommended_method: Method


class MethodInfo(BaseModel):
    id: Method
    label: str
    description: str


class GpuInfo(BaseModel):
    name: str
    memory_gb: float
    available: bool


class TrainingMeta(BaseModel):
    base_models: list[BaseModelInfo]
    methods: list[MethodInfo]
    gpu: GpuInfo


class ProblemResponse(BaseModel):
    type: str
    title: str
    status: int
    code: str
    detail: str
    trace_id: str


PROBLEM_RESPONSE = {
    "description": "Ошибка RFC 7807",
    "content": {"application/problem+json": {"schema": ProblemResponse.model_json_schema()}},
}
