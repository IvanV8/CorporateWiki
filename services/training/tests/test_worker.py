import asyncio
import json
from secrets import token_urlsafe

import httpx
import pytest
import pytest_asyncio
from conftest import APPROVED_EXAMPLES, TRAINER, DatasetServer
from sqlalchemy import select
from test_api import JOBS, assert_job_event, assert_problem, event_frames, new_job, outbox_for, validate

from app.clients.dataset import DatasetClient
from app.config import Settings
from app.db.models import Job
from app.main import create_app

INTERNAL = "/internal/v1/training"
CLAIM = f"{INTERNAL}/claim"
WORKER_TOKEN = token_urlsafe(16)
WORKER_HEADERS = {"X-Worker-Token": WORKER_TOKEN}
PROGRESS = {"step": 3, "total_steps": 12, "epoch": 0.25, "loss": 1.7, "val_loss": 1.8, "gpu_mem_gb": 9.13}


@pytest_asyncio.fixture
async def worker_api(sessions):
    datasets = DatasetServer()
    settings = Settings(
        auth_dev_mode=True,
        events_enabled=False,
        trainer_mode="worker",
        worker_token=WORKER_TOKEN,
        training_step_interval=0.025,
        sse_poll_interval=0.01,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(datasets.respond)) as outgoing:
        app = create_app(settings, sessions=sessions, dataset=DatasetClient(outgoing, "http://dataset"))
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://training", headers=WORKER_HEADERS
            ) as worker,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://training", headers=TRAINER
            ) as owner,
        ):
            yield worker, owner, app


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (CLAIM, None),
        (f"{INTERNAL}/jobs/missing:progress", PROGRESS),
        (f"{INTERNAL}/jobs/missing:finish", {"status": "succeeded"}),
    ],
)
@pytest.mark.parametrize(
    ("mode", "headers", "status", "code"),
    [
        ("worker", {}, 401, "INVALID_WORKER_TOKEN"),
        ("worker", {"X-Worker-Token": "invalid"}, 401, "INVALID_WORKER_TOKEN"),
        ("mock", WORKER_HEADERS, 409, "WORKER_MODE_DISABLED"),
    ],
)
async def test_worker_auth_and_mode(path, body, mode, headers, status, code):
    app = create_app(Settings(trainer_mode=mode, worker_token=WORKER_TOKEN, events_enabled=False))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://training"
    ) as client:
        assert_problem(await client.post(path, headers={**TRAINER, **headers}, json=body), status, code)


@pytest.mark.parametrize(
    ("operation", "body", "status", "code"),
    [
        ("progress", {**PROGRESS, "step": -1}, 422, "VALIDATION_ERROR"),
        ("finish", {"status": "cancelled"}, 422, "VALIDATION_ERROR"),
        ("progress", PROGRESS, 404, "JOB_NOT_FOUND"),
        ("finish", {"status": "failed"}, 404, "JOB_NOT_FOUND"),
    ],
)
async def test_worker_mutation_errors(worker_api, operation, body, status, code):
    worker, _, _ = worker_api
    response = await worker.post(f"{INTERNAL}/jobs/missing:{operation}", json=body)
    assert_problem(response, status, code)


async def test_claim_oldest_available_job_and_lock_each_job_once(worker_api, sessions):
    worker, owner, app = worker_api
    assert app.state.trainer_task is None
    assert (await owner.get("/readyz")).status_code == 200
    oldest, locked, newest = [await new_job(owner) for _ in range(3)]
    for queued in (oldest, locked, newest):
        assert queued["status"] == "queued"
        assert queued["mock"] is False
        assert "examples" not in queued

    response = await worker.post(CLAIM)
    assert response.status_code == 200, response.text
    claimed = response.json()
    validate(claimed, "ClaimResponse")
    assert claimed["examples"] == APPROVED_EXAMPLES
    job = claimed["job"]
    assert job["id"] == oldest["id"]
    assert job["status"] == "running"
    assert job["started_at"]
    assert job["log"][:-1] == oldest["log"]
    started, = await outbox_for(sessions, job["id"])
    assert_job_event(started.event, job, "started", "running")

    async with sessions() as session, session.begin():
        await session.execute(select(Job.id).where(Job.id == locked["id"]).with_for_update())
        async with asyncio.timeout(5):
            skipped = await worker.post(CLAIM)
        assert skipped.status_code == 200, skipped.text
        assert skipped.json()["job"]["id"] == newest["id"]

    simultaneous = await asyncio.gather(worker.post(CLAIM), worker.post(CLAIM))
    success, empty = sorted(simultaneous, key=lambda response: response.status_code)
    assert success.status_code == 200, success.text
    assert success.json()["job"]["id"] == locked["id"]
    assert empty.status_code == 204, empty.text
    assert empty.content == b""
    started, = await outbox_for(sessions, locked["id"])
    assert_job_event(started.event, success.json()["job"], "started", "running")


@pytest.mark.parametrize(
    ("outcome", "details", "event_name"),
    [
        ("succeeded", {"examples_trained": 17, "artifact_uri": "file:///adapters/job"}, "completed"),
        ("failed", {"examples_trained": 0, "error": "Trainer exhausted GPU memory"}, "failed"),
    ],
)
async def test_worker_finish(worker_api, sessions, outcome, details, event_name):
    worker, owner, _ = worker_api
    original = await new_job(owner)
    claim = await worker.post(CLAIM)
    assert claim.status_code == 200, claim.text
    claimed = claim.json()["job"]
    body = {"status": outcome, **details}
    path = f"{INTERNAL}/jobs/{original['id']}:finish"
    response = await worker.post(path, json=body)
    assert response.status_code == 200, response.text
    finished = response.json()
    validate(finished, "Job")
    assert finished["status"] == outcome
    assert finished["examples_used"] == details["examples_trained"]
    assert finished["finished_at"]
    assert finished["log"][:-1] == claimed["log"]
    started, terminal = await outbox_for(sessions, original["id"])
    assert_job_event(started.event, claimed, "started", "running")
    assert_job_event(terminal.event, finished, event_name, outcome)
    for field in details.keys() - {"examples_trained"}:
        assert finished[field] == terminal.event["data"][field] == details[field]
    assert_problem(await worker.post(path, json=body), 409, "JOB_NOT_RUNNING")
    assert len(await outbox_for(sessions, original["id"])) == 2


async def test_worker_cannot_update_cancelled_job(worker_api, sessions):
    worker, owner, _ = worker_api
    job = await new_job(owner)
    internal_path = f"{INTERNAL}/jobs/{job['id']}"
    public_path = f"{JOBS}/{job['id']}"
    progress_path = f"{internal_path}:progress"
    assert_problem(await worker.post(progress_path, json=PROGRESS), 409, "JOB_NOT_RUNNING")
    assert (await worker.post(CLAIM)).status_code == 200
    progress = await worker.post(progress_path, json=PROGRESS)
    assert progress.status_code == 200, progress.text
    response = await owner.post(f"{public_path}:cancel")
    assert response.status_code == 200, response.text
    cancelled = response.json()
    validate(cancelled, "Job")
    assert cancelled["status"] == "cancelled"
    assert cancelled["finished_at"]
    assert cancelled["progress"] == PROGRESS
    assert_problem(
        await worker.post(progress_path, json={**PROGRESS, "step": 4}),
        409,
        "JOB_NOT_RUNNING",
    )
    assert_problem(
        await worker.post(f"{internal_path}:finish", json={"status": "succeeded"}),
        409,
        "JOB_CANCELLED",
    )
    assert (await owner.get(public_path)).json() == cancelled
    started, = await outbox_for(sessions, job["id"])
    assert_job_event(started.event, progress.json(), "started", "running")


async def test_worker_progress_reaches_live_sse(worker_api):
    worker, owner, app = worker_api
    job = await new_job(owner)
    claim = await worker.post(CLAIM)
    assert claim.status_code == 200, claim.text
    progress_frames = asyncio.Queue[dict]()

    async def observe_stream(scope, receive, send):
        # HTTPX buffers response bodies, so observe progress frames before it returns the response.
        async def send_with_progress(message):
            if message["type"] == "http.response.body":
                frame = message.get("body", b"")
                if frame.startswith(b"event: progress\n"):
                    progress_frames.put_nowait(json.loads(frame.split(b"\n")[1].removeprefix(b"data: ")))
            await send(message)

        await app(scope, receive, send_with_progress)

    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=observe_stream), base_url="http://training", headers=TRAINER
        ) as stream_client,
        asyncio.timeout(5),
        asyncio.TaskGroup() as tasks,
    ):
        stream = tasks.create_task(stream_client.get(f"{JOBS}/{job['id']}/events"))
        initial = await progress_frames.get()
        assert initial["step"] == 0

        internal_path = f"{INTERNAL}/jobs/{job['id']}"
        message = "Adapter checkpoint written"
        response = await worker.post(f"{internal_path}:progress", json={**PROGRESS, "message": message})
        assert response.status_code == 200, response.text
        updated = response.json()
        validate(updated, "Job")
        assert updated["progress"] == PROGRESS
        assert updated["log"][-1]["message"] == message
        assert await progress_frames.get() == PROGRESS

        finished = await worker.post(f"{internal_path}:finish", json={"status": "succeeded"})
        assert finished.status_code == 200, finished.text

    frames = event_frames(stream.result())
    assert ("log", updated["log"][-1]) in frames
    assert frames[-1] == ("done", {"status": "succeeded"})
