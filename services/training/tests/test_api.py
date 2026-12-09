import asyncio
import json
import time
from pathlib import Path
from uuid import uuid4

import httpx
import jwt
import pytest
import yaml
from conftest import DATASET_ID
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from jsonschema import Draft202012Validator, FormatChecker
from sqlalchemy import select, update

from app.config import Settings
from app.db.models import DeadLetter, Outbox, now
from app.domain.trainer import Trainer
from app.events.worker import OutboxWorker
from app.main import create_app

ROOT = Path(__file__).resolve().parents[3]
CONTRACT = yaml.safe_load(
    (ROOT / "contracts" / "openapi" / "training-service.yaml").read_text(encoding="utf-8")
)
JOBS = "/v1/training/jobs"
META = "/v1/training/meta"
BASE_MODEL = "Qwen/Qwen2.5-7B-Instruct"


def validate(value, schema):
    Draft202012Validator(
        {"$ref": f"#/components/schemas/{schema}", "components": CONTRACT["components"]},
        format_checker=FormatChecker(),
    ).validate(value)


def assert_problem(response, status, code=None):
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    problem = response.json()
    validate(problem, "Problem")
    assert problem["status"] == status
    assert problem["code"]
    assert problem["trace_id"] == response.headers["X-Trace-Id"]
    if code:
        assert problem["code"] == code


def request_body(**overrides):
    return {"dataset_id": DATASET_ID, "base_model": BASE_MODEL, "method": "qlora", **overrides}


def key_headers(**overrides):
    return {"Idempotency-Key": str(uuid4()), **overrides}


async def new_job(client, **overrides):
    response = await client.post(JOBS, json=request_body(**overrides), headers=key_headers())
    assert response.status_code == 201, response.text
    job = response.json()
    validate(job, "Job")
    return job


def event_frames(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    frames = []
    for block in response.text.replace("\r\n", "\n").split("\n\n"):
        fields = {}
        for line in block.splitlines():
            if line and not line.startswith(":"):
                name, value = line.split(":", 1)
                fields.setdefault(name, []).append(value.lstrip(" "))
        if fields:
            frames.append((fields["event"][0], json.loads("\n".join(fields["data"]))))
    assert frames
    assert frames[-1][0] == "done"
    assert sum(name == "done" for name, _ in frames) == 1
    return frames


async def wait_for_running(client, path):
    async with asyncio.timeout(5):
        while True:
            response = await client.get(path)
            assert response.status_code == 200, response.text
            job = response.json()
            if job["status"] == "running" and job["progress"]["step"] >= 1:
                return job
            assert job["status"] in {"queued", "running"}
            await asyncio.sleep(0.01)


async def test_contract_operation_ids_health_and_metrics():
    app = create_app(Settings(events_enabled=False))
    actual = app.openapi()["paths"]
    for path, operations in CONTRACT["paths"].items():
        for method, operation in operations.items():
            if method in {"get", "post"}:
                assert actual[path][method]["operationId"] == operation["operationId"]

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://training"
    ) as client:
        health = await client.get("/healthz", headers={"X-Trace-Id": "health-test"})
        assert health.status_code == 200
        assert health.headers["X-Trace-Id"] == "health-test"
        assert (await client.get("/metrics")).status_code == 200


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", JOBS),
        ("POST", JOBS),
        ("GET", f"{JOBS}/missing"),
        ("POST", f"{JOBS}/missing:cancel"),
        ("GET", f"{JOBS}/missing/events"),
        ("GET", META),
    ],
)
async def test_dev_auth_is_disabled_in_production(method, path):
    app = create_app(Settings(auth_dev_mode=False, events_enabled=False))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://training"
    ) as client:
        if method == "POST" and path == JOBS:
            response = await client.post(
                path, json=request_body(), headers=key_headers(**{"X-Dev-User": "alice:admin:hr"})
            )
        else:
            response = await client.request(method, path, headers={"X-Dev-User": "alice:admin:hr"})
        assert_problem(response, 401)


async def test_signed_act_token_and_gpu_metadata():
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    settings = Settings(
        auth_dev_mode=False,
        events_enabled=False,
        act_keys={"test": public.decode()},
        gpu_name="Configured GPU",
        gpu_memory_gb=12,
    )
    app = create_app(settings)
    issued = int(time.time())
    token = jwt.encode(
        {
            "sub": "alice",
            "roles": ["admin"],
            "spaces": ["hr"],
            "iss": settings.act_issuer,
            "aud": settings.act_audience,
            "iat": issued,
            "exp": issued + 60,
        },
        private,
        algorithm="EdDSA",
        headers={"kid": "test"},
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://training"
    ) as client:
        response = await client.get(META, headers={"X-Act-Token": token})
        assert response.status_code == 200, response.text
        metadata = response.json()
        validate(metadata, "TrainingMeta")
        assert metadata["gpu"]["name"] == "Configured GPU"
        assert metadata["gpu"]["memory_gb"] == 12
        assert {model["id"] for model in metadata["base_models"]} == {
            "Qwen/Qwen2.5-0.5B-Instruct",
            BASE_MODEL,
            "Qwen/Qwen2.5-14B-Instruct",
        }
        assert {method["id"] for method in metadata["methods"]} == {"sft", "lora", "qlora"}


async def test_create_idempotency_version_and_approved_count(api):
    client, datasets = api
    body = request_body(hyperparams={"batch_size": 6, "epochs": 4})
    headers = key_headers()
    first, concurrent = await asyncio.gather(
        client.post(JOBS, json=body, headers=headers), client.post(JOBS, json=body, headers=headers)
    )
    assert first.status_code == concurrent.status_code == 201
    job = first.json()
    validate(job, "Job")
    assert concurrent.json()["id"] == job["id"]
    assert job["dataset_version"] == 7
    assert job["examples_used"] == 19
    assert job["mock"] is True
    assert job["created_by"] == "alice"
    assert job["progress"]["total_steps"] == 16
    assert job["hyperparams"]["max_seq_length"] == 512
    assert any(entry["level"] == "warn" and "4-bit" in entry["message"] for entry in job["log"])
    assert [(call.method, call.url.path) for call in datasets.calls] == [
        ("GET", "/v1/datasets/approved"),
        ("GET", "/v1/datasets/approved/examples"),
    ]
    assert dict(datasets.calls[-1].url.params) == {"status": "approved", "limit": "200"}
    assert all(call.headers["X-Act-Token"] == "forward-this" for call in datasets.calls)

    calls = len(datasets.calls)
    datasets.responses.pop(DATASET_ID)
    replay = await client.post(JOBS, json=body, headers=headers)
    assert replay.status_code == 201
    assert replay.json()["id"] == job["id"]
    assert len(datasets.calls) == calls
    assert_problem(
        await client.post(JOBS, json={**body, "note": "Changed"}, headers=headers),
        422,
        "IDEMPOTENCY_KEY_REUSED",
    )
    page = (await client.get(JOBS)).json()
    validate(page, "JobPage")
    assert [item["id"] for item in page["items"]] == [job["id"]]
    assert (await client.get("/readyz")).status_code == 200


@pytest.mark.parametrize(
    ("dataset_id", "status", "code"),
    [
        ("missing", 422, "DATASET_NOT_FOUND"),
        ("empty", 422, "NO_APPROVED_EXAMPLES"),
        ("forbidden", 403, None),
    ],
)
async def test_dataset_rejections(api, dataset_id, status, code):
    client, _ = api
    response = await client.post(JOBS, json=request_body(dataset_id=dataset_id), headers=key_headers())
    assert_problem(response, status, code)
    assert (await client.get(JOBS)).json()["items"] == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"method": "unsupported"},
        {"note": "x" * 1001},
        {"hyperparams": {"learning_rate": 0.0000009}},
        {"hyperparams": {"learning_rate": 0.010001}},
        {"hyperparams": {"epochs": 0}},
        {"hyperparams": {"epochs": 21}},
        {"hyperparams": {"epochs": 2.5}},
        {"hyperparams": {"batch_size": 0}},
        {"hyperparams": {"batch_size": 17}},
        {"hyperparams": {"lora_r": 3}},
        {"hyperparams": {"lora_r": 129}},
        {"hyperparams": {"max_seq_length": 127}},
        {"hyperparams": {"max_seq_length": 4097}},
        {"hyperparams": {"gradient_checkpointing": "true"}},
    ],
)
async def test_invalid_payload_rejected_before_dataset_request(overrides):
    app = create_app(Settings(auth_dev_mode=True, events_enabled=False))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://training",
        headers={"X-Dev-User": "alice:admin:hr"},
    ) as client:
        response = await client.post(JOBS, json=request_body(**overrides), headers=key_headers())
        assert_problem(response, 422, "VALIDATION_ERROR")


async def test_list_pagination_status_and_owner_scope(api):
    client, _ = api
    jobs = [await new_job(client, method=method) for method in ("lora", "sft", "qlora")]
    for job in jobs[:2]:
        assert any(entry["level"] == "warn" and "fp16" in entry["message"] for entry in job["log"])
    response = await client.get(JOBS, params={"limit": 2})
    assert response.status_code == 200, response.text
    page = response.json()
    validate(page, "JobPage")
    assert len(page["items"]) == 2
    response = await client.get(JOBS, params={"limit": 2, "cursor": page["next_cursor"]})
    assert response.status_code == 200, response.text
    rest = response.json()
    validate(rest, "JobPage")
    assert len(rest["items"]) == 1
    assert not rest.get("next_cursor")
    assert {item["id"] for item in page["items"] + rest["items"]} == {job["id"] for job in jobs}

    job_path = f"{JOBS}/{jobs[-1]['id']}"
    outsider = {"X-Dev-User": "bob:admin:other"}
    assert (await client.get(JOBS, headers=outsider)).json()["items"] == []
    assert_problem(await client.get(job_path, headers=outsider), 404, "JOB_NOT_FOUND")
    assert_problem(await client.get(f"{job_path}/events", headers=outsider), 404, "JOB_NOT_FOUND")
    assert_problem(await client.post(f"{job_path}:cancel", headers=outsider), 404, "JOB_NOT_FOUND")

    assert (await client.post(f"{job_path}:cancel")).status_code == 200
    cancelled = await client.get(JOBS, params={"status": "cancelled"})
    assert [job["id"] for job in cancelled.json()["items"]] == [jobs[-1]["id"]]
    for query in ("limit=0", "limit=101", "status=unknown", "cursor=bad"):
        assert_problem(await client.get(f"{JOBS}?{query}"), 422)
    for headers in ({}, {"Idempotency-Key": "not-a-uuid"}):
        assert_problem(await client.post(JOBS, json=request_body(), headers=headers), 422, "VALIDATION_ERROR")


async def test_live_and_completed_sse_include_progress_checkpoints_and_final_state(api):
    client, _ = api
    job = await new_job(client, hyperparams={"epochs": 1})
    path = f"{JOBS}/{job['id']}"
    async with asyncio.timeout(5):
        frames = event_frames(await client.get(f"{path}/events"))
    progress = [payload for name, payload in frames if name == "progress"]
    assert progress
    for payload in progress:
        assert set(payload) == {"step", "total_steps", "epoch", "loss", "val_loss", "gpu_mem_gb"}
    assert progress[-1]["step"] == progress[-1]["total_steps"] == 19
    assert progress[-1]["epoch"] == 1
    assert progress[-1]["loss"] < 2.5
    assert any(payload["val_loss"] is not None for payload in progress)
    assert any(
        "контрольная точка сохранена" in payload["message"].lower()
        for name, payload in frames
        if name == "log"
    )

    done = frames[-1][1]
    assert done["status"] == "succeeded"
    response = await client.get(path)
    assert response.status_code == 200, response.text
    completed = response.json()
    validate(completed, "Job")
    assert completed["status"] == "succeeded"
    assert completed["artifact_uri"] == f"s3://training/{job['id']}/adapter"
    assert completed["finished_at"]
    async with asyncio.timeout(2):
        replay = event_frames(await client.get(f"{path}/events"))
    assert [payload for name, payload in replay if name == "log"] == completed["log"]
    assert replay[-1][1] == done
    assert_problem(await client.post(f"{path}:cancel"), 409, "JOB_NOT_CANCELLABLE")


async def test_cancel_stops_running_progress_and_skips_queued_job(api):
    client, _ = api
    job = await new_job(client, hyperparams={"epochs": 20})
    path = f"{JOBS}/{job['id']}"
    running = await wait_for_running(client, path)
    queued = await new_job(client, hyperparams={"epochs": 20})
    queued_path = f"{JOBS}/{queued['id']}"
    response = await client.post(f"{queued_path}:cancel")
    assert response.status_code == 200, response.text
    assert response.json()["progress"]["step"] == 0
    assert response.json()["status"] == "cancelled"

    response = await client.post(f"{path}:cancel")
    assert response.status_code == 200, response.text
    cancelled = response.json()
    validate(cancelled, "Job")
    assert cancelled["status"] == "cancelled"
    assert cancelled["progress"]["step"] >= running["progress"]["step"]
    assert cancelled["finished_at"]
    assert cancelled.get("artifact_uri") is None
    async with asyncio.timeout(2):
        frames = event_frames(await client.get(f"{path}/events"))
    assert frames[-1][1]["status"] == "cancelled"
    await asyncio.sleep(0.08)
    assert (await client.get(path)).json()["progress"] == cancelled["progress"]
    assert_problem(await client.post(f"{path}:cancel"), 409, "JOB_NOT_CANCELLABLE")


async def outbox_for(sessions, job_id):
    async with sessions() as session:
        rows = (await session.scalars(select(Outbox).order_by(Outbox.created_at))).all()
    return [row for row in rows if row.event["data"]["job_id"] == job_id]


def assert_job_event(event, job, event_name, status):
    assert event["specversion"] == "1.0"
    assert event["id"]
    assert event["source"] == "training"
    assert event["type"] == f"training.job.{event_name}.v1"
    assert event["subject"].endswith(job["id"])
    assert event["datacontenttype"] == "application/json"
    assert FormatChecker().conforms(event["time"], "date-time")
    assert event["data"]["job_id"] == job["id"]
    assert event["data"]["status"] == status
    for field in ("dataset_id", "dataset_version", "base_model", "method", "examples_used", "mock"):
        assert event["data"][field] == job[field]


async def test_started_and_completed_cloud_events_are_persisted(api, sessions):
    client, _ = api
    job = await new_job(client, hyperparams={"epochs": 1, "batch_size": 16})
    async with asyncio.timeout(5):
        frames = event_frames(await client.get(f"{JOBS}/{job['id']}/events"))
    assert frames[-1][1]["status"] == "succeeded"
    started, completed = await outbox_for(sessions, job["id"])
    assert started.event["id"] != completed.event["id"]
    assert_job_event(started.event, job, "started", "running")
    assert_job_event(completed.event, job, "completed", "succeeded")
    assert completed.event["data"]["artifact_uri"] == f"s3://training/{job['id']}/adapter"


async def test_trainer_error_persists_failed_status_and_event(api, sessions, monkeypatch):
    def fail_step(self, job):
        raise RuntimeError("step failure")

    monkeypatch.setattr(Trainer, "progress_for_step", fail_step)
    client, _ = api
    job = await new_job(client)
    path = f"{JOBS}/{job['id']}"
    async with asyncio.timeout(5):
        frames = event_frames(await client.get(f"{path}/events"))
    assert frames[-1][1]["status"] == "failed"
    response = await client.get(path)
    assert response.status_code == 200, response.text
    failed_job = response.json()
    validate(failed_job, "Job")
    assert failed_job["status"] == "failed"
    assert failed_job["error"]
    assert failed_job["finished_at"]
    started, failed = await outbox_for(sessions, job["id"])
    assert_job_event(started.event, job, "started", "running")
    assert_job_event(failed.event, job, "failed", "failed")
    assert failed.event["data"]["error"] == failed_job["error"]


class EventSink:
    def __init__(self):
        self.fail = True
        self.calls = []

    async def publish(self, subject, payload, **kwargs):
        self.calls.append((subject, json.loads(payload), kwargs))
        if self.fail:
            raise RuntimeError("JetStream unavailable")


async def test_outbox_retry_dead_letter_and_publish_deduplication(api, sessions):
    client, _ = api
    job = await new_job(client, hyperparams={"epochs": 20})
    path = f"{JOBS}/{job['id']}"
    await wait_for_running(client, path)
    assert (await client.post(f"{path}:cancel")).status_code == 200
    row, = await outbox_for(sessions, job["id"])
    sink = EventSink()
    settings = Settings(events_enabled=False)
    worker = OutboxWorker(settings, sessions)
    worker.js = sink

    await worker.relay_once()
    retry, = await outbox_for(sessions, job["id"])
    assert retry.attempts == 1
    assert retry.published_at is None
    assert retry.next_attempt_at > now()
    await worker.relay_once()
    assert len(sink.calls) == 1

    for _ in range(4):
        async with sessions() as session, session.begin():
            await session.execute(update(Outbox).where(Outbox.id == row.id).values(next_attempt_at=now()))
        await worker.relay_once()
    async with sessions() as session:
        dead, = (await session.scalars(select(DeadLetter))).all()
        assert dead.event == row.event
    await worker.relay_once()
    assert len(sink.calls) == 5

    second_job = await new_job(client, hyperparams={"epochs": 20})
    second_path = f"{JOBS}/{second_job['id']}"
    await wait_for_running(client, second_path)
    assert (await client.post(f"{second_path}:cancel")).status_code == 200
    sink.fail = False
    await worker.relay_once()
    await worker.relay_once()
    assert len(sink.calls) == 6
    subject, payload, kwargs = sink.calls[-1]
    assert subject == payload["type"] == "training.job.started.v1"
    assert kwargs["headers"]["Nats-Msg-Id"] == payload["id"]
    published, = await outbox_for(sessions, second_job["id"])
    assert published.published_at is not None
