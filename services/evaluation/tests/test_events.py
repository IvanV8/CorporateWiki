import json

from jsonschema import FormatChecker
from sqlalchemy import select, update
from test_api import RUNS, new_run, run_frames, validate

from app.config import Settings
from app.db.models import DeadLetter, Outbox, now
from app.domain import runner
from app.events.worker import OutboxWorker


async def outbox_for(sessions, run_id):
    async with sessions() as session:
        rows = (await session.scalars(select(Outbox).order_by(Outbox.created_at))).all()
    return [row for row in rows if row.event["data"]["run_id"] == run_id]


def assert_run_event(event, run, name):
    assert event["specversion"] == "1.0"
    assert event["id"]
    assert event["type"] == f"evaluation.run.{name}.v1"
    assert event["source"] == "evaluation"
    assert event["subject"].endswith(run["id"])
    assert event["datacontenttype"] == "application/json"
    assert FormatChecker().conforms(event["time"], "date-time")
    assert event["data"]["run_id"] == run["id"]
    for field in ("status", "dataset_id", "dataset_version", "baseline_model", "candidate_model", "metrics"):
        assert event["data"][field] == run[field]


async def test_completed_cloud_event_is_persisted(api, sessions):
    client, _ = api
    run = await new_run(client, sample_size=3)
    path = f"{RUNS}/{run['id']}"
    frames = await run_frames(client, path)
    assert frames[-1][1]["status"] == "succeeded"
    response = await client.get(path)
    assert response.status_code == 200
    completed = response.json()
    (row,) = await outbox_for(sessions, run["id"])
    assert_run_event(row.event, completed, "completed")


async def test_scoring_error_persists_failed_status_and_cloud_event(api, sessions, monkeypatch):
    def fail_case(*args, **kwargs):
        raise RuntimeError("Scoring failed")

    monkeypatch.setattr(runner, "evaluate_case", fail_case)
    client, _ = api
    run = await new_run(client)
    path = f"{RUNS}/{run['id']}"
    frames = await run_frames(client, path)
    assert frames[-1][1]["status"] == "failed"
    assert all(name != "case" for name, _ in frames)
    response = await client.get(path)
    assert response.status_code == 200, response.text
    failed = response.json()
    validate(failed, "Run")
    assert failed["status"] == "failed"
    assert failed["finished_at"]
    assert failed["error"]
    (row,) = await outbox_for(sessions, run["id"])
    assert_run_event(row.event, failed, "failed")
    assert row.event["data"]["error"] == failed["error"]


class EventSink:
    def __init__(self):
        self.fail = True
        self.calls = []

    async def publish(self, subject, payload, **kwargs):
        self.calls.append((subject, json.loads(payload), kwargs))
        if self.fail:
            raise RuntimeError("JetStream unavailable")


async def test_relay_backoff_dead_letter_and_publish_deduplication(api, sessions):
    client, _ = api
    run = await new_run(client, sample_size=1)
    assert (await run_frames(client, f"{RUNS}/{run['id']}"))[-1][1]["status"] == "succeeded"
    (row,) = await outbox_for(sessions, run["id"])
    sink = EventSink()
    worker = OutboxWorker(Settings(events_enabled=False), sessions)
    worker.js = sink

    await worker.relay_once()
    (retry,) = await outbox_for(sessions, run["id"])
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
        (dead,) = (await session.scalars(select(DeadLetter))).all()
    assert dead.event == row.event
    await worker.relay_once()
    assert len(sink.calls) == 5

    next_run = await new_run(client, sample_size=1)
    assert (await run_frames(client, f"{RUNS}/{next_run['id']}"))[-1][1]["status"] == "succeeded"
    sink.fail = False
    await worker.relay_once()
    await worker.relay_once()
    assert len(sink.calls) == 6
    subject, payload, kwargs = sink.calls[-1]
    assert subject == "events.evaluation.run.completed.v1"
    assert payload["type"] == "evaluation.run.completed.v1"
    assert kwargs["headers"]["Nats-Msg-Id"] == payload["id"]
    (published,) = await outbox_for(sessions, next_run["id"])
    assert published.published_at is not None
