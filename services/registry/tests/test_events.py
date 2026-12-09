import json

from jsonschema import FormatChecker
from sqlalchemy import select, update
from test_api import DEPLOYMENTS, deploy, key_headers, new_model

from app.config import Settings
from app.db.models import DeadLetter, Outbox, now
from app.events.worker import OutboxWorker


async def outbox_rows(sessions):
    async with sessions() as db:
        return (await db.scalars(select(Outbox).order_by(Outbox.created_at, Outbox.id))).all()


async def test_events_include_version_and_deployment_history(api, sessions):
    client, _ = api
    traceparent = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    client.headers["traceparent"] = traceparent
    first = await new_model(client)
    second = await new_model(client, 2)
    await deploy(client, first)
    await deploy(client, second)
    headers = key_headers()
    for _ in range(2):
        response = await client.post(DEPLOYMENTS, json={"alias": "consultant"}, headers=headers)
        assert response.status_code == 200, response.text

    rows = await outbox_rows(sessions)
    assert len({row.id for row in rows}) == 5
    for row, name, model in zip(
        rows,
        ["registered", "registered", "deployed", "deployed", "rolled_back"],
        [first, second, first, second, first],
        strict=True,
    ):
        event = row.event
        assert event["specversion"] == "1.0"
        assert event["id"] == row.id
        assert event["source"] == "registry"
        assert event["type"] == f"registry.model.{name}.v1"
        assert event["subject"].endswith(model["id"])
        assert event["traceparent"] == traceparent
        assert event["datacontenttype"] == "application/json"
        assert FormatChecker().conforms(event["time"], "date-time")
        assert event["data"]["model_version_id"] == model["id"]
        assert event["data"]["alias"] == model["alias"]
        assert event["data"]["version"] == model["version"]

    deploy_event, rollback_event = (row.event["data"] for row in rows[-2:])
    assert (deploy_event["action"], deploy_event["previous_version_id"]) == ("deploy", first["id"])
    assert (rollback_event["action"], rollback_event["previous_version_id"]) == ("rollback", second["id"])


class EventSink:
    def __init__(self):
        self.fail = True
        self.calls = []

    async def publish(self, subject, payload, **kwargs):
        self.calls.append((subject, json.loads(payload), kwargs))
        if self.fail:
            raise RuntimeError("JetStream unavailable")


async def test_relay_retries_to_dlq_and_reuses_the_cloud_event_id(api, sessions):
    client, _ = api
    await new_model(client)
    (row,) = await outbox_rows(sessions)
    sink = EventSink()
    worker = OutboxWorker(Settings(events_enabled=False), sessions)
    worker.js = sink

    await worker.relay_once()
    (retry,) = await outbox_rows(sessions)
    assert retry.attempts == 1
    assert retry.published_at is None
    assert retry.next_attempt_at > now()
    await worker.relay_once()
    assert len(sink.calls) == 1

    for _ in range(4):
        async with sessions() as db, db.begin():
            await db.execute(update(Outbox).where(Outbox.id == row.id).values(next_attempt_at=now()))
        await worker.relay_once()
    async with sessions() as db:
        (dead,) = (await db.scalars(select(DeadLetter))).all()
    assert dead.event == row.event
    await worker.relay_once()
    assert len(sink.calls) == 5
    assert all(call[2]["headers"]["Nats-Msg-Id"] == row.id for call in sink.calls)

    await new_model(client, 2)
    sink.fail = False
    await worker.relay_once()
    await worker.relay_once()
    assert len(sink.calls) == 6
    subject, payload, kwargs = sink.calls[-1]
    assert subject == "events.registry.model.registered.v1"
    assert kwargs["headers"]["Nats-Msg-Id"] == payload["id"]
    _, published = await outbox_rows(sessions)
    assert published.published_at is not None
