import asyncio
from uuid import uuid4

import pytest
from conftest import (
    ADMIN,
    EDITOR,
    OUTSIDER,
    READER,
    assert_json,
    assert_problem,
    create_dataset,
    create_example,
    keyed,
)
from sqlalchemy import select

from app.db.models import OutboxEvent


async def test_dataset_crud_and_pagination(client):
    primary = await create_dataset(client, description="Initial description")
    secondary = await create_dataset(client, name="Second dataset")
    assert primary["status"] == "draft"
    assert primary["version"] == 1
    assert primary["created_by"] == "curator"
    assert primary["examples_total"] == primary["examples_pending"] == primary["examples_approved"] == 0

    path = f"/v1/datasets/{primary['id']}"
    assert assert_json(await client.get(path, headers=READER), 200, "Dataset") == primary
    patched = await client.patch(
        path, headers=EDITOR, json={"name": "Renamed dataset", "description": "Changed", "status": "ready"}
    )
    updated = assert_json(patched, 200, "Dataset")
    assert (updated["name"], updated["description"], updated["status"]) == (
        "Renamed dataset", "Changed", "ready"
    )

    result = await client.get("/v1/datasets", headers=READER, params={"status": "ready"})
    assert assert_json(result, 200, "DatasetPage")["items"] == [updated]
    result = await client.get("/v1/datasets", headers=READER, params={"limit": 1})
    first = assert_json(result, 200, "DatasetPage")
    assert len(first["items"]) == 1
    assert first["next_cursor"]
    result = await client.get(
        "/v1/datasets", headers=READER, params={"limit": 1, "cursor": first["next_cursor"]}
    )
    second = assert_json(result, 200, "DatasetPage")
    assert len(second["items"]) == 1
    assert {item["id"] for item in first["items"] + second["items"]} == {primary["id"], secondary["id"]}

    deleted = await client.delete(f"/v1/datasets/{secondary['id']}", headers=EDITOR)
    assert deleted.status_code == 204, deleted.text
    assert not deleted.content
    assert_problem(await client.get(f"/v1/datasets/{secondary['id']}", headers=READER), 404)


async def test_example_crud_search_and_draft_deletion(client):
    dataset = await create_dataset(client)
    base = f"/v1/datasets/{dataset['id']}"
    first = await create_example(client, dataset["id"], source_version="2.0")
    second = await create_example(client, dataset["id"], question="Where is payroll?")
    path = f"/v1/examples/{first['id']}"
    assert first["author"] == "curator"
    assert first["status"] == "draft"
    assert first["source_version"] == "2.0"
    assert assert_json(await client.get(path, headers=READER), 200, "Example") == first
    result = await client.patch(
        path, headers=EDITOR, json={"category": "HR", "question": "Request a vacation?"}
    )
    updated = assert_json(result, 200, "Example")
    assert updated["question"] == "Request a vacation?"
    assert updated["category"] == "HR"
    result = await client.get(f"{base}/examples", headers=READER, params={"q": "vacation", "status": "draft"})
    assert assert_json(result, 200, "ExamplePage")["items"] == [updated]

    result = await client.get(f"{base}/examples", headers=READER, params={"limit": 1})
    page_one = assert_json(result, 200, "ExamplePage")
    result = await client.get(
        f"{base}/examples", headers=READER, params={"limit": 1, "cursor": page_one["next_cursor"]}
    )
    page_two = assert_json(result, 200, "ExamplePage")
    assert len(page_one["items"]) == len(page_two["items"]) == 1
    assert {example["id"] for example in page_one["items"] + page_two["items"]} == {first["id"], second["id"]}

    deleted = await client.delete(path, headers=EDITOR)
    assert deleted.status_code == 204, deleted.text
    assert not deleted.content
    assert_problem(await client.get(path, headers=READER), 404)
    counts = assert_json(await client.get(base, headers=READER), 200, "Dataset")
    assert (counts["examples_total"], counts["examples_pending"], counts["examples_approved"]) == (1, 0, 0)


@pytest.mark.parametrize("outcome", ["approved", "rejected"])
async def test_review_roles_transitions_and_outbox(client, sessions, outcome):
    dataset = await create_dataset(client)
    draft = await create_example(client, dataset["id"])
    example_path = f"/v1/examples/{draft['id']}"
    dataset_path = f"/v1/datasets/{dataset['id']}"

    jump = await client.patch(example_path, headers=ADMIN, json={"status": outcome})
    assert_problem(jump, 409, "INVALID_TRANSITION")
    submitted = await client.patch(example_path, headers=EDITOR, json={"status": "pending"})
    assert assert_json(submitted, 200, "Example")["status"] == "pending"
    counts = assert_json(await client.get(dataset_path, headers=READER), 200, "Dataset")
    assert (counts["examples_total"], counts["examples_pending"], counts["examples_approved"]) == (1, 1, 0)

    assert_problem(await client.patch(example_path, headers=EDITOR, json={"status": outcome}), 403)
    assert_problem(
        await client.patch(example_path, headers=EDITOR, json={"question": "A late change"}),
        409,
        "INVALID_TRANSITION",
    )
    response = await client.patch(example_path, headers=ADMIN, json={"status": outcome})
    result = assert_json(response, 200, "Example")
    assert result["status"] == outcome
    assert result["reviewed_by"] == "reviewer"
    assert result["reviewed_at"]
    counts = assert_json(await client.get(dataset_path, headers=READER), 200, "Dataset")
    assert (counts["examples_total"], counts["examples_pending"], counts["examples_approved"]) == (
        1, 0, int(outcome == "approved")
    )
    replay = await client.patch(example_path, headers=ADMIN, json={"status": outcome})
    assert_problem(replay, 409, "INVALID_TRANSITION")
    assert assert_json(await client.get(example_path, headers=READER), 200, "Example") == result

    async with sessions() as session:
        events = (await session.scalars(select(OutboxEvent))).all()
    event, = events
    envelope = event.payload
    assert event.published_at is None
    assert envelope["specversion"] == "1.0"
    assert envelope["source"] == "dataset"
    assert envelope["type"] == event.event_type == f"dataset.example.{outcome}.v1"
    assert envelope["id"] and envelope["time"] and envelope["subject"]
    assert envelope["datacontenttype"] == "application/json"
    assert envelope["traceparent"].split("-")[1] == response.headers["x-trace-id"]
    assert envelope["data"]["dataset_id"] == dataset["id"]
    assert envelope["data"]["example_id"] == draft["id"]
    assert envelope["data"]["status"] == outcome
    assert envelope["data"]["reviewed_by"] == "reviewer"


async def test_role_permissions_and_space_scope(client):
    dataset = await create_dataset(client)
    example = await create_example(client, dataset["id"])
    dataset_path = f"/v1/datasets/{dataset['id']}"
    examples_path = f"{dataset_path}/examples"
    example_path = f"/v1/examples/{example['id']}"
    import_body = {"format": "csv", "content_base64": "cXVlc3Rpb24scmVmZXJlbmNlX2Fuc3dlcgo="}

    for method, path, body in [
        ("POST", "/v1/datasets", {"name": "Forbidden creation"}),
        ("PATCH", dataset_path, {"description": "Forbidden change"}),
        ("DELETE", dataset_path, None),
        ("POST", examples_path, {"question": "Question", "reference_answer": "Answer"}),
        ("PATCH", example_path, {"question": "Forbidden change"}),
        ("DELETE", example_path, None),
        ("POST", f"{dataset_path}/import", import_body),
        ("POST", f"{dataset_path}/import:preview", import_body),
    ]:
        response = await client.request(method, path, headers=keyed(READER), json=body)
        assert_problem(response, 403)

    result = await client.get("/v1/datasets", headers=OUTSIDER)
    assert assert_json(result, 200, "DatasetPage")["items"] == []
    for path in (dataset_path, examples_path, example_path):
        assert_problem(await client.get(path, headers=OUTSIDER), 404)
    assert_problem(await client.patch(example_path, headers=OUTSIDER, json={"question": "Hidden"}), 404)
    assert_problem(await client.delete(dataset_path, headers=OUTSIDER), 404)
    result = await client.get(examples_path, headers=READER)
    assert assert_json(result, 200, "ExamplePage")["items"] == [example]


async def test_concurrent_idempotent_creation(client):
    dataset_headers = keyed()
    body = {"name": "One logical dataset"}
    left, right = await asyncio.gather(
        client.post("/v1/datasets", headers=dataset_headers, json=body),
        client.post("/v1/datasets", headers=dataset_headers, json=body),
    )
    dataset = assert_json(left, 201, "Dataset")
    assert assert_json(right, 201, "Dataset") == dataset
    assert_problem(await client.post("/v1/datasets", headers=dataset_headers, json={"name": "Changed"}), 409)

    path = f"/v1/datasets/{dataset['id']}/examples"
    headers = keyed()
    body = {"question": "Question", "reference_answer": "Answer"}
    left, right = await asyncio.gather(
        client.post(path, headers=headers, json=body),
        client.post(path, headers=headers, json=body),
    )
    example = assert_json(left, 201, "Example")
    assert assert_json(right, 201, "Example") == example
    assert_problem(await client.post(path, headers=headers, json={**body, "question": "Changed"}), 409)
    result = await client.get(path, headers=READER)
    assert assert_json(result, 200, "ExamplePage")["items"] == [example]


async def test_missing_resources_and_problem_validation(client):
    dataset = await create_dataset(client)
    example = await create_example(client, dataset["id"])
    dataset_path = f"/v1/datasets/{dataset['id']}"
    example_path = f"/v1/examples/{example['id']}"
    missing_dataset = f"/v1/datasets/{uuid4()}"
    missing_example = f"/v1/examples/{uuid4()}"

    for method, path, body in [
        ("GET", missing_dataset, None),
        ("PATCH", missing_dataset, {"description": "Missing"}),
        ("DELETE", missing_dataset, None),
        ("GET", f"{missing_dataset}/examples", None),
        ("POST", f"{missing_dataset}/examples", {"question": "Question", "reference_answer": "Answer"}),
        ("GET", missing_example, None),
        ("PATCH", missing_example, {"question": "New question"}),
        ("DELETE", missing_example, None),
        ("GET", "/v1/datasets/not-a-uuid", None),
    ]:
        assert_problem(await client.request(method, path, headers=keyed(), json=body), 404)

    for method, path, body in [
        ("GET", "/v1/datasets?limit=201", None),
        ("GET", "/v1/datasets?status=pending", None),
        ("POST", "/v1/datasets", {"name": ""}),
        ("PATCH", dataset_path, {}),
        ("GET", f"{dataset_path}/examples?limit=0", None),
        ("GET", f"{dataset_path}/examples?q={'x' * 201}", None),
        ("POST", f"{dataset_path}/examples", {"question": "Missing answer"}),
        ("PATCH", example_path, {}),
        ("PATCH", example_path, {"status": "ready"}),
    ]:
        response = await client.request(method, path, headers=keyed(), json=body)
        assert_problem(response, 422)

    for path, body in [
        ("/v1/datasets", {"name": "Missing key"}),
        (f"{dataset_path}/examples", {"question": "Question", "reference_answer": "Answer"}),
    ]:
        assert_problem(await client.post(path, headers=EDITOR, json=body), 422)
        response = await client.post(path, headers={**EDITOR, "Idempotency-Key": "bad-key"}, json=body)
        assert_problem(response, 422)
