import asyncio
from uuid import uuid4

import httpx
import pytest
import yaml
from conftest import EVALUATION_METRICS, READER, SERVICE
from jsonschema import Draft202012Validator, FormatChecker

from app.config import Settings
from app.main import create_app

MODELS = "/v1/registry/models"
DEPLOYMENTS = "/v1/registry/deployments"
ACTIVE = "/v1/registry/active"
META = "/v1/registry/meta"
BASE_MODEL = "Qwen/Qwen2.5-7B-Instruct"
CONTRACT = yaml.safe_load(
    (SERVICE.parents[1] / "contracts" / "openapi" / "registry-service.yaml").read_text(encoding="utf-8")
)


def json_schema(value):
    if isinstance(value, dict):
        schema = {key: json_schema(child) for key, child in value.items()}
        if schema.pop("nullable", False):
            schema["type"] = [schema["type"], "null"]
        return schema
    if isinstance(value, list):
        return [json_schema(child) for child in value]
    return value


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
    assert problem["trace_id"] == response.headers["X-Trace-Id"]
    assert problem["code"]
    if code is not None:
        assert problem["code"] == code


def request_body(version=1, **overrides):
    return {"alias": "consultant", "kind": "base", "base_model": BASE_MODEL, "version": version, **overrides}


def key_headers(**overrides):
    return {"Idempotency-Key": str(uuid4()), **overrides}


async def new_model(client, version=1, **overrides):
    response = await client.post(MODELS, json=request_body(version, **overrides), headers=key_headers())
    assert response.status_code == 201, response.text
    validate(response.json(), "ModelVersion")
    return response.json()


async def deploy(client, model, **kwargs):
    response = await client.post(f"{MODELS}/{model['id']}:deploy", **kwargs)
    assert response.status_code == 200, response.text
    validate(response.json(), "ActiveDeployment")
    return response.json()


async def test_contract_operations_health_meta_and_production_auth():
    app = create_app(Settings(auth_dev_mode=False, events_enabled=False))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://registry") as client:
        schema = (await client.get("/openapi.json")).json()
        for path, spec in CONTRACT["paths"].items():
            for method in ("get", "post"):
                if method in spec:
                    assert schema["paths"][path][method]["operationId"] == spec[method]["operationId"]
        assert (await client.get("/healthz")).status_code == 200
        assert (await client.get("/metrics")).status_code == 200
        assert_problem(await client.get(META, headers=READER), 401, "AUTHENTICATION_REQUIRED")

    dev_app = create_app(Settings(auth_dev_mode=True, events_enabled=False))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=dev_app), base_url="http://registry", headers=READER
    ) as client:
        response = await client.get(META)
        assert response.status_code == 200, response.text
        meta = response.json()
        validate(meta, "RegistryMeta")
        assert meta["aliases"] == ["consultant"]
        assert set(meta["base_models"]) == {BASE_MODEL, "Qwen/Qwen2.5-14B-Instruct"}
        assert set(meta["statuses"]) == {"registered", "evaluated", "deployed", "retired"}


@pytest.mark.parametrize(
    ("method", "path", "kwargs"),
    [
        ("GET", MODELS, {}),
        ("POST", MODELS, {"json": request_body(), "headers": key_headers()}),
        ("GET", f"{MODELS}/missing", {}),
        ("POST", f"{MODELS}/missing:deploy", {}),
        ("POST", f"{MODELS}/missing:retire", {}),
        ("GET", DEPLOYMENTS, {}),
        ("POST", DEPLOYMENTS, {"json": {"alias": "consultant"}, "headers": key_headers()}),
        ("GET", ACTIVE, {}),
        ("GET", META, {}),
    ],
)
async def test_business_operations_require_auth(method, path, kwargs):
    app = create_app(Settings(auth_dev_mode=True, events_enabled=False))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://registry") as client:
        assert_problem(await client.request(method, path, **kwargs), 401, "AUTHENTICATION_REQUIRED")


async def test_version_uniqueness_registration_replays_and_missing_resources(api):
    client, evaluations = api
    headers = key_headers()
    body = request_body()
    first, second = await asyncio.gather(
        client.post(MODELS, json=body, headers=headers),
        client.post(MODELS, json=body, headers=headers),
    )
    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    model = first.json()
    validate(model, "ModelVersion")
    assert model["status"] == "registered"
    assert_problem(await client.post(MODELS, json=body, headers=key_headers()), 409, "VERSION_EXISTS")
    conflicting = await client.post(MODELS, json=request_body(2), headers=headers)
    assert_problem(conflicting, 422, "IDEMPOTENCY_KEY_REUSED")
    assert (await new_model(client, alias="another"))["version"] == 1
    assert not evaluations.calls

    await deploy(client, model)
    assert (await client.get(f"{MODELS}/{model['id']}")).json()["status"] == "deployed"
    assert (await client.post(MODELS, json=body, headers=headers)).json() == model
    assert_problem(await client.get(f"{MODELS}/does-not-exist"), 404)
    for action in ("deploy", "retire"):
        assert_problem(await client.post(f"{MODELS}/does-not-exist:{action}"), 404)
    assert (await client.get("/readyz")).status_code == 200


async def test_adapter_evaluation_is_required_and_only_succeeded_runs_are_accepted(api):
    client, evaluations = api
    for evaluation_id, status, code in (
        (None, 422, "EVALUATION_REQUIRED"),
        ("missing", 422, "EVALUATION_NOT_FOUND"),
        ("running", 422, "EVALUATION_NOT_COMPLETED"),
        ("failed", 422, "EVALUATION_NOT_COMPLETED"),
        ("forbidden", 403, "EVALUATION_FORBIDDEN"),
        ("outage", 503, "EVALUATION_UNAVAILABLE"),
    ):
        body = request_body(kind="adapter")
        if evaluation_id is not None:
            body["evaluation_id"] = evaluation_id
        assert_problem(await client.post(MODELS, json=body, headers=key_headers()), status, code)
    assert (await client.get(MODELS)).json()["items"] == []

    headers = key_headers()
    body = request_body(kind="adapter", evaluation_id="finished", artifact_uri="s3://adapters/a")
    response = await client.post(MODELS, json=body, headers=headers)
    assert response.status_code == 201, response.text
    model = response.json()
    validate(model, "ModelVersion")
    assert model["status"] == "evaluated"
    assert model["metrics"] == EVALUATION_METRICS
    assert (await deploy(client, model))["evaluation_id"] == "finished"
    assert (await new_model(client, 2, kind="adapter", evaluation_id="finished", metrics={"accuracy": 0}))[
        "metrics"
    ] == {"accuracy": 0}

    assert [call.url.path for call in evaluations.calls] == [
        f"/v1/evaluations/{run}"
        for run in ("missing", "running", "failed", "forbidden", "outage", "finished", "finished")
    ]
    assert all(call.method == "GET" for call in evaluations.calls)
    assert all(call.headers["X-Act-Token"] == "dev-act-token" for call in evaluations.calls)
    evaluations.responses.pop("finished")
    assert (await client.post(MODELS, json=body, headers=headers)).json() == model
    assert len(evaluations.calls) == 7


async def test_validation(api):
    client, _ = api
    for body, headers in (
        (request_body(), {}),
        (request_body(), {"Idempotency-Key": "bad"}),
        ({key: value for key, value in request_body().items() if key != "alias"}, key_headers()),
        (request_body(version=0), key_headers()),
        (request_body(metrics={"accuracy": 1.01}), key_headers()),
    ):
        assert_problem(await client.post(MODELS, json=body, headers=headers), 422)
    assert_problem(await client.post(DEPLOYMENTS, json={}, headers=key_headers()), 422)
    assert_problem(await client.post(DEPLOYMENTS, json={"alias": "consultant"}), 422)
    assert_problem(await client.post(f"{MODELS}/missing:deploy", json={"note": "a" * 501}), 422)
    for path in (
        f"{MODELS}?limit=0", f"{MODELS}?kind=unknown", f"{MODELS}?status=unknown", f"{DEPLOYMENTS}?limit=201"
    ):
        assert_problem(await client.get(path), 422)


async def test_deploy_rollback_retire_and_history(api):
    client, _ = api
    first, second = [await new_model(client, version) for version in (1, 2)]
    other = await new_model(client, alias="other")
    rollback = {"alias": first["alias"]}
    assert_problem(await client.post(f"{MODELS}/{first['id']}:deploy", headers=READER), 403)
    assert_problem(await client.post(DEPLOYMENTS, json=rollback, headers=key_headers(**READER)), 403)

    first_active = await deploy(client, first, json={"note": "initial"})
    assert first_active["model_version_id"] == first["id"]
    assert_problem(await client.post(f"{MODELS}/{first['id']}:deploy"), 409, "ALREADY_ACTIVE")
    assert_problem(await client.post(f"{MODELS}/{first['id']}:retire"), 409, "ACTIVE_DEPLOYMENT")
    assert_problem(
        await client.post(DEPLOYMENTS, json=rollback, headers=key_headers()), 409, "NO_PREVIOUS_DEPLOYMENT"
    )
    same_target = {**rollback, "to_version_id": first["id"]}
    assert_problem(
        await client.post(DEPLOYMENTS, json=same_target, headers=key_headers()), 409, "ALREADY_ACTIVE"
    )

    await deploy(client, other)
    await deploy(client, second)
    demoted = (await client.get(f"{MODELS}/{first['id']}")).json()
    assert demoted["status"] == "evaluated"
    wrong_alias = {**rollback, "to_version_id": other["id"]}
    assert_problem(
        await client.post(DEPLOYMENTS, json=wrong_alias, headers=key_headers()), 409, "NO_PREVIOUS_DEPLOYMENT"
    )

    headers = key_headers()
    response = await client.post(DEPLOYMENTS, json=rollback, headers=headers)
    assert response.status_code == 200, response.text
    rolled_back = response.json()
    validate(rolled_back, "ActiveDeployment")
    assert rolled_back["model_version_id"] == first["id"]
    assert (await client.post(DEPLOYMENTS, json=rollback, headers=headers)).json() == rolled_back
    assert (await client.get(f"{MODELS}/{second['id']}")).json()["status"] == "evaluated"
    active = (await client.get(ACTIVE)).json()
    validate(active, "ActiveList")
    assert {item["model_version_id"] for item in active["items"]} == {first["id"], other["id"]}

    response = await client.get(DEPLOYMENTS, params={"alias": first["alias"], "limit": 2})
    page = response.json()
    validate(page, "DeploymentPage")
    response = await client.get(DEPLOYMENTS, params={"alias": first["alias"], "cursor": page["next_cursor"]})
    rest = response.json()
    validate(rest, "DeploymentPage")
    latest, previous, initial = page["items"] + rest["items"]
    assert latest["action"] == "rollback"
    assert latest["previous_version_id"] == second["id"]
    assert latest["actor"] == "alice"
    assert (previous["action"], previous["previous_version_id"]) == ("deploy", first["id"])
    assert initial.get("previous_version_id") is None
    assert initial["note"] == "initial"

    response = await client.post(f"{MODELS}/{second['id']}:retire")
    assert response.status_code == 200, response.text
    retired = response.json()
    validate(retired, "ModelVersion")
    assert retired["status"] == "retired"
    assert retired["retired_at"]
    for target in (rollback, {**rollback, "to_version_id": second["id"]}):
        assert_problem(
            await client.post(DEPLOYMENTS, json=target, headers=key_headers()), 409, "NO_PREVIOUS_DEPLOYMENT"
        )
    response = await client.post(f"{MODELS}/{second['id']}:deploy")
    assert_problem(response, 409, "MODEL_NOT_DEPLOYABLE")

    third = await new_model(client, 3)
    explicit = {**rollback, "to_version_id": third["id"]}
    response = await client.post(DEPLOYMENTS, json=explicit, headers=key_headers())
    assert response.status_code == 200, response.text
    assert response.json()["model_version_id"] == third["id"]


async def test_model_filters_and_pagination(api):
    client, _ = api
    models = [await new_model(client, version) for version in (1, 2, 3)]
    await deploy(client, models[0])
    params = {"kind": "base", "status": "registered", "limit": 1}
    first = (await client.get(MODELS, params=params)).json()
    validate(first, "ModelPage")
    second = (await client.get(MODELS, params={**params, "cursor": first["next_cursor"]})).json()
    validate(second, "ModelPage")
    assert {item["id"] for item in first["items"] + second["items"]} == {models[1]["id"], models[2]["id"]}
    assert not second.get("next_cursor")


async def test_concurrent_deployments_leave_one_active_version_and_a_complete_history(api):
    client, _ = api
    models = [await new_model(client, version) for version in (1, 2)]
    await asyncio.gather(*(deploy(client, model) for model in models))
    history = (await client.get(DEPLOYMENTS)).json()
    latest, initial = history["items"]
    assert latest["previous_version_id"] == initial["model_version_id"]
    assert initial.get("previous_version_id") is None
    active = (await client.get(ACTIVE)).json()["items"]
    assert [item["model_version_id"] for item in active] == [latest["model_version_id"]]
    assert {item["model_version_id"] for item in history["items"]} == {model["id"] for model in models}
