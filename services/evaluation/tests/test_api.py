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

from app.config import Settings
from app.main import create_app

ROOT = Path(__file__).resolve().parents[3]
RUNS = "/v1/evaluations"
META = f"{RUNS}/meta"
BASELINE = "Qwen/Qwen2.5-7B-Instruct"
CANDIDATE = "qwen2.5-7b-qlora-v1"
METRIC_IDS = {"accuracy", "baseline_accuracy", "groundedness", "baseline_groundedness", "citation_quality"}


def json_schema(value):
    if isinstance(value, dict):
        schema = {key: json_schema(child) for key, child in value.items()}
        if schema.pop("nullable", False):
            schema["type"] = [schema["type"], "null"]
        return schema
    if isinstance(value, list):
        return [json_schema(child) for child in value]
    return value


CONTRACT = yaml.safe_load(
    (ROOT / "contracts" / "openapi" / "evaluation-service.yaml").read_text(encoding="utf-8")
)


def validate(value, schema):
    Draft202012Validator(
        {"$ref": f"#/components/schemas/{schema}", "components": json_schema(CONTRACT["components"])},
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
    if code is not None:
        assert problem["code"] == code


def request_body(**overrides):
    return {
        "dataset_id": DATASET_ID,
        "baseline_model": BASELINE,
        "candidate_model": CANDIDATE,
        **overrides,
    }


def key_headers(**overrides):
    return {"Idempotency-Key": str(uuid4()), **overrides}


async def new_run(client, **overrides):
    response = await client.post(RUNS, json=request_body(**overrides), headers=key_headers())
    assert response.status_code == 201, response.text
    run = response.json()
    validate(run, "Run")
    return run


async def run_frames(client, path):
    async with asyncio.timeout(5):
        response = await client.get(f"{path}/events")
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
            assert len(fields["event"]) == 1
            frames.append((fields["event"][0], json.loads("\n".join(fields["data"]))))
    assert frames
    assert frames[-1][0] == "done"
    assert sum(name == "done" for name, _ in frames) == 1
    return frames


async def wait_for_case(client, path):
    async with asyncio.timeout(5):
        while True:
            response = await client.get(path)
            assert response.status_code == 200, response.text
            run = response.json()
            assert run["status"] in {"queued", "running"}
            if run["status"] == "running" and run["progress"]["completed"] > 0:
                return run
            await asyncio.sleep(0.01)


async def test_contract_operation_ids_health_and_metrics():
    app = create_app(Settings(events_enabled=False))
    paths = app.openapi()["paths"]
    for path, operations in CONTRACT["paths"].items():
        for method, operation in operations.items():
            if method in {"get", "post"}:
                assert paths[path][method]["operationId"] == operation["operationId"]

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://evaluation"
    ) as client:
        health = await client.get("/healthz", headers={"X-Trace-Id": "health-test"})
        assert health.status_code == 200
        assert health.headers["X-Trace-Id"] == "health-test"
        assert (await client.get("/metrics")).status_code == 200


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", RUNS),
        ("POST", RUNS),
        ("GET", f"{RUNS}/missing"),
        ("POST", f"{RUNS}/missing:cancel"),
        ("GET", f"{RUNS}/missing/results"),
        ("GET", f"{RUNS}/missing/events"),
        ("GET", META),
    ],
)
async def test_dev_auth_is_disabled_in_production(method, path):
    app = create_app(Settings(auth_dev_mode=False, events_enabled=False))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://evaluation",
        headers={"X-Dev-User": "alice:admin:hr"},
    ) as client:
        if method == "POST" and path == RUNS:
            response = await client.post(path, json=request_body(), headers=key_headers())
        else:
            response = await client.request(method, path)
        assert_problem(response, 401)


async def test_signed_act_token_and_metadata():
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    settings = Settings(auth_dev_mode=False, events_enabled=False, act_keys={"test": public.decode()})
    app = create_app(settings)
    issued = int(time.time())
    token = jwt.encode(
        {
            "sub": "alice",
            "roles": [],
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
        transport=httpx.ASGITransport(app=app), base_url="http://evaluation"
    ) as client:
        response = await client.get(META, headers={"X-Act-Token": token})
    assert response.status_code == 200, response.text
    metadata = response.json()
    validate(metadata, "EvalMeta")
    assert {model["id"]: model["kind"] for model in metadata["models"]} == {
        BASELINE: "base",
        "Qwen/Qwen2.5-14B-Instruct": "base",
        CANDIDATE: "adapter",
    }
    assert {metric["id"] for metric in metadata["metrics"]} == METRIC_IDS


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        (request_body(sample_size=0), key_headers()),
        (request_body(sample_size=1001), key_headers()),
        (request_body(sample_size=1.5), key_headers()),
        (request_body(note="x" * 1001), key_headers()),
        (request_body(candidate_model=7), key_headers()),
        ({"dataset_id": DATASET_ID, "baseline_model": BASELINE}, key_headers()),
        (request_body(), {}),
        (request_body(), {"Idempotency-Key": "not-a-uuid"}),
    ],
)
async def test_invalid_create_rejected_before_fetching_dataset(body, headers):
    app = create_app(Settings(auth_dev_mode=True, events_enabled=False))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://evaluation",
        headers={"X-Dev-User": "alice:admin:hr"},
    ) as client:
        response = await client.post(RUNS, json=body, headers=headers)
    assert_problem(response, 422, "VALIDATION_ERROR")


@pytest.mark.parametrize(
    ("dataset_id", "status", "code"),
    [
        ("missing", 422, "DATASET_NOT_FOUND"),
        ("empty", 422, "NO_APPROVED_EXAMPLES"),
        ("forbidden", 403, None),
    ],
)
async def test_dataset_rejections(api, dataset_id, status, code):
    client, datasets = api
    response = await client.post(RUNS, json=request_body(dataset_id=dataset_id), headers=key_headers())
    assert_problem(response, status, code)
    assert [call.url.path for call in datasets.calls] == [f"/v1/datasets/{dataset_id}"]
    assert (await client.get(RUNS)).json()["items"] == []


async def test_create_idempotency_and_dataset_request(api):
    client, datasets = api
    headers = key_headers()
    body = request_body(sample_size=9)
    first, concurrent = await asyncio.gather(
        client.post(RUNS, json=body, headers=headers),
        client.post(RUNS, json=body, headers=headers),
    )
    assert first.status_code == concurrent.status_code == 201
    run = first.json()
    validate(run, "Run")
    assert concurrent.json()["id"] == run["id"]
    assert run["dataset_version"] == 7
    assert run["progress"]["total"] == 9
    assert run["created_by"] == "alice"
    assert run["mock"] is True
    assert {call.url.path for call in datasets.calls} == {
        f"/v1/datasets/{DATASET_ID}",
        f"/v1/datasets/{DATASET_ID}/examples",
    }
    assert all(
        call.method == "GET" and call.headers["X-Act-Token"] == "mock-act-token" for call in datasets.calls
    )
    assert all(
        dict(call.url.params) == {"status": "approved", "limit": "200"}
        for call in datasets.calls
        if call.url.path.endswith("/examples")
    )
    calls = len(datasets.calls)
    datasets.responses.pop(DATASET_ID)
    replay = await client.post(RUNS, json=body, headers=headers)
    assert replay.status_code == 201
    assert replay.json()["id"] == run["id"]
    assert len(datasets.calls) == calls
    assert_problem(
        await client.post(RUNS, json={**body, "note": "Changed"}, headers=headers),
        422,
        "IDEMPOTENCY_KEY_REUSED",
    )
    page = (await client.get(RUNS)).json()
    validate(page, "RunPage")
    assert [item["id"] for item in page["items"]] == [run["id"]]
    assert (await client.get("/readyz")).status_code == 200


async def test_large_sample_requests_next_dataset_page(api):
    client, datasets = api
    datasets.examples = [dict(datasets.examples[0], id=f"sample-{index}") for index in range(220)]
    datasets.responses[DATASET_ID] = datasets.dataset(DATASET_ID, 8, len(datasets.examples))
    run = await new_run(client, sample_size=207)
    assert run["dataset_version"] == 8
    assert run["progress"]["total"] == 207
    requests = [dict(call.url.params) for call in datasets.calls if call.url.path.endswith("/examples")]
    assert requests == [
        {"status": "approved", "limit": "200"},
        {"status": "approved", "limit": "200", "cursor": "200"},
    ]
    assert (await client.post(f"{RUNS}/{run['id']}:cancel")).status_code == 200


async def test_run_pagination_and_owner_scope(api):
    client, _ = api
    runs = [await new_run(client, sample_size=size) for size in (2, 3, 4)]
    response = await client.get(RUNS, params={"limit": 2})
    assert response.status_code == 200, response.text
    first = response.json()
    validate(first, "RunPage")
    assert len(first["items"]) == 2
    assert first["next_cursor"]
    response = await client.get(RUNS, params={"limit": 2, "cursor": first["next_cursor"]})
    assert response.status_code == 200, response.text
    rest = response.json()
    validate(rest, "RunPage")
    assert len(rest["items"]) == 1
    assert not rest.get("next_cursor")
    assert {item["id"] for item in first["items"] + rest["items"]} == {run["id"] for run in runs}

    outsider = {"X-Dev-User": "bob:admin:other"}
    result = await client.get(RUNS, headers=outsider)
    assert result.status_code == 200
    assert result.json()["items"] == []
    for run_id, headers in ((runs[0]["id"], outsider), ("missing", {})):
        path = f"{RUNS}/{run_id}"
        assert_problem(await client.get(path, headers=headers), 404, "RUN_NOT_FOUND")
        assert_problem(await client.get(f"{path}/results", headers=headers), 404, "RUN_NOT_FOUND")
        assert_problem(await client.get(f"{path}/events", headers=headers), 404, "RUN_NOT_FOUND")
        assert_problem(await client.post(f"{path}:cancel", headers=headers), 404, "RUN_NOT_FOUND")

    for query in ("limit=0", "limit=201", "status=unknown", "cursor=bad"):
        assert_problem(await client.get(f"{RUNS}?{query}"), 422)
    for query in ("limit=0", "limit=201", "verdict=unknown", "cursor=bad"):
        assert_problem(await client.get(f"{RUNS}/{runs[0]['id']}/results?{query}"), 422)


async def test_sse_results_metrics_and_deterministic_replay(api):
    client, datasets = api
    run = await new_run(client, sample_size=17)
    path = f"{RUNS}/{run['id']}"
    frames = await run_frames(client, path)
    assert {name for name, _ in frames} == {"case", "progress", "done"}
    assert frames[-1][1]["status"] == "succeeded"
    progress = [payload for name, payload in frames if name == "progress"]
    assert all(payload["total"] == 17 for payload in progress)
    assert [payload["completed"] for payload in progress] == sorted(
        payload["completed"] for payload in progress
    )
    assert progress[-1]["completed"] == 17
    assert "accuracy" in progress[-1]
    validate(progress[-1]["metrics"], "Metrics")

    cases = [payload for name, payload in frames if name == "case"]
    assert len({case["id"] for case in cases}) == len(cases) == 17
    assert [case["question"] for case in cases] == [row["question"] for row in datasets.examples[:17]]
    for case, example in zip(cases, datasets.examples, strict=False):
        validate(case, "ResultCase")
        assert case["run_id"] == run["id"]
        assert case["expected"] == example["reference_answer"]
        assert case.get("source_document") == example["source_document"]
        if case["candidate_ok"]:
            assert case["verdict"] == "ok"
        elif case.get("source_document"):
            assert case["verdict"] == "wrong"
        else:
            assert case["verdict"] == "missing_source"
    assert {case["verdict"] for case in cases} == {"ok", "wrong", "missing_source"}

    finished = await client.get(path)
    assert finished.status_code == 200, finished.text
    completed = finished.json()
    validate(completed, "Run")
    assert completed["started_at"] and completed["finished_at"]
    assert completed["status"] == "succeeded"
    sources = [case for case in cases if case.get("source_document")]
    candidate_grounded = sum(case["candidate_ok"] for case in sources)
    baseline_grounded = sum(case["baseline_ok"] for case in sources)
    assert completed["metrics"] == {
        "accuracy": round(sum(case["candidate_ok"] for case in cases) / len(cases), 4),
        "baseline_accuracy": round(sum(case["baseline_ok"] for case in cases) / len(cases), 4),
        "groundedness": round(candidate_grounded / len(cases), 4),
        "baseline_groundedness": round(baseline_grounded / len(cases), 4),
        "citation_quality": round(candidate_grounded / len(sources), 4),
    }
    assert progress[-1]["accuracy"] == completed["metrics"]["accuracy"]
    assert progress[-1]["metrics"] == completed["metrics"]
    assert completed["metrics"]["accuracy"] >= completed["metrics"]["baseline_accuracy"]
    assert completed["metrics"]["groundedness"] >= completed["metrics"]["baseline_groundedness"]
    assert completed["metrics"]["citation_quality"] >= round(baseline_grounded / len(sources), 4)

    page_response = await client.get(f"{path}/results", params={"limit": 8})
    assert page_response.status_code == 200, page_response.text
    page = page_response.json()
    validate(page, "ResultPage")
    assert len(page["items"]) == 8
    rest_response = await client.get(f"{path}/results", params={"cursor": page["next_cursor"]})
    assert rest_response.status_code == 200, rest_response.text
    rest = rest_response.json()
    assert page["items"] + rest["items"] == cases
    assert not rest.get("next_cursor")
    for verdict in ("ok", "wrong", "missing_source"):
        result = await client.get(f"{path}/results", params={"verdict": verdict})
        assert result.status_code == 200, result.text
        assert result.json()["items"] == [case for case in cases if case["verdict"] == verdict]

    replay = await run_frames(client, path)
    assert [payload for name, payload in replay if name == "case"] == cases
    assert replay[-1][1] == frames[-1][1]
    assert_problem(await client.post(f"{path}:cancel"), 409, "RUN_NOT_CANCELLABLE")

    duplicate = await new_run(client, sample_size=17)
    repeated = await run_frames(client, f"{RUNS}/{duplicate['id']}")
    repeated_cases = [payload for name, payload in repeated if name == "case"]
    fields = (
        "question",
        "expected",
        "baseline_answer",
        "candidate_answer",
        "baseline_ok",
        "candidate_ok",
        "verdict",
    )
    assert [tuple(case[field] for field in fields) for case in repeated_cases] == [
        tuple(case[field] for field in fields) for case in cases
    ]


async def test_cancel_stops_progress_preserves_results_and_filters_status(api):
    client, _ = api
    run = await new_run(client)
    path = f"{RUNS}/{run['id']}"
    running = await wait_for_case(client, path)
    queued = await new_run(client)
    queued_cancel = await client.post(f"{RUNS}/{queued['id']}:cancel")
    assert queued_cancel.status_code == 200, queued_cancel.text
    assert queued_cancel.json()["status"] == "cancelled"
    assert queued_cancel.json()["progress"]["completed"] == 0

    cancel = await client.post(f"{path}:cancel")
    assert cancel.status_code == 200, cancel.text
    cancelled = cancel.json()
    validate(cancelled, "Run")
    assert cancelled["status"] == "cancelled"
    assert cancelled["finished_at"]
    completed = cancelled["progress"]["completed"]
    assert running["progress"]["completed"] <= completed < cancelled["progress"]["total"]
    frames = await run_frames(client, path)
    assert frames[-1][1]["status"] == "cancelled"
    assert sum(name == "case" for name, _ in frames) == completed

    await asyncio.sleep(0.08)
    assert (await client.get(path)).json() == cancelled
    assert len((await client.get(f"{path}/results")).json()["items"]) == completed
    page = await client.get(RUNS, params={"status": "cancelled"})
    assert page.status_code == 200
    assert {item["id"] for item in page.json()["items"]} == {run["id"], queued["id"]}
    assert_problem(await client.post(f"{path}:cancel"), 409, "RUN_NOT_CANCELLABLE")
