import asyncio
import json
import math
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import fakeredis.aioredis
import httpx
import jwt
import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from jsonschema import Draft202012Validator, FormatChecker
from redis.exceptions import ConnectionError

from app.api.schemas import ChatRequest
from app.config import ModelConfig, Settings
from app.domain.errors import ProviderError
from app.main import create_app

ROOT = Path(__file__).resolve().parents[3]
CONTRACT = yaml.safe_load((ROOT / "contracts/openapi/models-service.yaml").read_text(encoding="utf-8"))
ADMIN = {"X-Dev-User": "alice:admin:space-a"}
MEMBER = {"X-Dev-User": "bob:member:space-b"}
CHAT = {"model": "primary", "messages": [{"role": "user", "content": "Правила отпуска"}]}


def validate(data, schema):
    wrapper = {"$ref": f"#/components/schemas/{schema}", "components": CONTRACT["components"]}
    Draft202012Validator(wrapper, format_checker=FormatChecker()).validate(data)


def chunk(text=None, finish=None):
    return {
        "id": "cmpl-test",
        "object": "chat.completion.chunk",
        "model": "primary",
        "choices": [{"index": 0, "delta": {"content": text} if text else {}, "finish_reason": finish}],
    }


class Runtime:
    def __init__(self):
        self.calls = []
        self.fail_primary = False
        self.timeout_primary = False
        self.down = False

    def __call__(self, request):
        self.calls.append(request)
        assert request.url.host == "runtime"
        if request.method == "GET":
            return httpx.Response(503 if self.down else 200, json={"items": []})
        payload = json.loads(request.content)
        if payload["model"] == "primary":
            if self.fail_primary:
                return httpx.Response(503)
            if self.timeout_primary:
                raise httpx.ReadTimeout("before token", request=request)
        if request.url.path == "/v1/chat/completions":
            if payload.get("stream"):
                frames = [chunk("Отпуск "), chunk("по регламенту"), chunk(finish="stop")]
                body = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames)
                return httpx.Response(
                    200, text=body + "data: [DONE]\n\n", headers={"content-type": "text/event-stream"}
                )
            return httpx.Response(
                200,
                json={
                    "id": "cmpl-test",
                    "object": "chat.completion",
                    "model": payload["model"],
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "По регламенту"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 4, "completion_tokens": 3, "total_tokens": 7},
                },
            )
        if request.url.path == "/v1/embeddings":
            return httpx.Response(
                200,
                json={"data": [{"index": i, "embedding": [3, 4, 0]} for i, _ in enumerate(payload["input"])]},
            )
        if request.url.path == "/v1/rerank":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"index": 0, "score": 0.1},
                        {"index": 2, "score": 0.9},
                        {"index": 1, "score": 0.9},
                    ]
                },
            )
        raise AssertionError(request.url)


@asynccontextmanager
async def service(runtime=None, **overrides):
    runtime = runtime or Runtime()
    config = [
        {"id": "primary", "kind": "chat", "runtime": "mock", "url": "http://runtime"},
        {"id": "backup", "kind": "chat", "runtime": "mock", "url": "http://runtime"},
        {"id": "embedding", "kind": "embedding", "runtime": "mock", "url": "http://runtime", "dimension": 3},
        {"id": "reranker", "kind": "rerank", "runtime": "mock", "url": "http://runtime"},
    ]
    options = {"models_config": config, "auth_dev_mode": True, "rate_limit_rps": 100}
    options.update(overrides)
    settings = Settings(**options)
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    # Avoid requiring a platform-specific Lua runtime in unit tests.
    counts = {}

    async def eval_quota(script, count, key):
        counts[key] = counts.get(key, 0) + 1
        return counts[key]

    redis.eval = AsyncMock(side_effect=eval_quota)
    outbox_lock = asyncio.Lock()
    redis.lock = lambda *args, **kwargs: outbox_lock
    async with httpx.AsyncClient(transport=httpx.MockTransport(runtime)) as upstream:
        app = create_app(settings, http_client=upstream, redis_client=redis)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://gateway"
        ) as client:
            yield client, app, runtime, redis
    await redis.aclose()


@pytest.mark.asyncio
async def test_health_registry_and_contract():
    async with service() as (client, app, runtime, redis):
        assert (await client.get("/healthz")).json() == {"status": "ok"}
        assert (await client.get("/readyz")).status_code == 200
        response = await client.get("/v1/models", headers=ADMIN)
        for model in response.json()["items"]:
            validate(model, "ModelInfo")
            assert "url" not in model
        assert (await client.get("/metrics")).status_code == 200
        assert await redis.get("model:status:primary") == '"ready"'


@pytest.mark.asyncio
async def test_chat_and_usage():
    async with service() as (client, app, runtime, redis):
        for _ in range(3):
            response = await client.post("/v1/chat/completions", headers=ADMIN, json=CHAT)
            assert response.status_code == 200
            validate(response.json(), "ChatResponse")
        records = (await client.get("/v1/usage?group_by=model", headers=ADMIN)).json()["items"]
        assert len(records) == 1
        validate(records[0], "UsageRecord")
        assert records[0]["requests"] == 3
        assert records[0]["prompt_tokens"] == 12
        assert records[0]["completion_tokens"] == 9
        assert (await client.get("/v1/usage", headers=MEMBER)).status_code == 403
        assert (await client.get("/v1/usage?group_by=bad", headers=ADMIN)).status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["fail_primary", "timeout_primary"])
@pytest.mark.parametrize("stream", [False, True])
async def test_fallback_before_first_token(failure, stream):
    runtime = Runtime()
    setattr(runtime, failure, True)
    async with service(runtime) as (client, app, runtime, redis):
        response = await client.post(
            "/v1/chat/completions",
            headers=ADMIN,
            json={**CHAT, "stream": stream, "fallback": {"models": ["backup"]}},
        )
        assert response.status_code == 200
        if stream:
            frames = [line[6:] for line in response.text.splitlines() if line.startswith("data: ")]
            assert frames[-1] == "[DONE]"
            chunks = [json.loads(frame) for frame in frames[:-1]]
            assert len(chunks) >= 2
            assert all(item["object"] == "chat.completion.chunk" for item in chunks)
            assert chunks[-1]["model_fallback_used"] is True
        else:
            assert response.json()["model_fallback_used"] is True
            assert response.json()["model"] == "backup"


@pytest.mark.asyncio
async def test_fallback_disabled_and_nonretryable_errors():
    runtime = Runtime()
    runtime.fail_primary = True
    async with service(runtime) as (client, app, runtime, redis):
        response = await client.post(
            "/v1/chat/completions", headers=ADMIN, json={**CHAT, "fallback": {"enabled": False}}
        )
        assert response.status_code == 503
        assert response.headers["Retry-After"] == "30"
        assert response.json()["code"] == "MODEL_UNAVAILABLE"
        validate(response.json(), "Problem")
        app.state.gateway.provider.chat = AsyncMock(side_effect=ProviderError(False))
        response = await client.post("/v1/chat/completions", headers=ADMIN, json=CHAT)
        assert response.status_code == 502
        assert app.state.gateway.provider.chat.await_count == 1


@pytest.mark.asyncio
async def test_cache_partial_hits_normalization_and_batch_limits():
    async with service() as (client, app, runtime, redis):
        payload = {"model": "embedding", "input": ["Отпуск", "Регламент"]}
        first = (await client.post("/v1/embeddings", headers=ADMIN, json=payload)).json()
        validate(first, "EmbeddingsResponse")
        assert all(not item["cached"] for item in first["data"])
        for item in first["data"]:
            assert len(item["embedding"]) == 3
            assert math.hypot(*item["embedding"]) == pytest.approx(1)
        second = (await client.post("/v1/embeddings", headers=ADMIN, json=payload)).json()
        assert second["usage"]["cache_hits"] == 2
        assert second["data"][0]["embedding"] == first["data"][0]["embedding"]
        mixed = (
            await client.post(
                "/v1/embeddings", headers=ADMIN, json={**payload, "input": ["Отпуск", "Новый текст"]}
            )
        ).json()
        assert [item["cached"] for item in mixed["data"]] == [True, False]
        raw = (
            await client.post("/v1/embeddings", headers=ADMIN, json={**payload, "normalize": False})
        ).json()
        assert raw["data"][0]["embedding"] == [3, 4, 0]
        response = await client.post("/v1/embeddings", headers=ADMIN, json={**payload, "input": ["a"] * 129})
        assert response.status_code == 422
        validate(response.json(), "Problem")
        response = await client.post("/v1/embeddings", headers=ADMIN, json={**payload, "input": "я" * 131073})
        assert response.status_code == 413


@pytest.mark.asyncio
async def test_dimension_failure_and_redis_outage():
    async with service() as (client, app, runtime, redis):
        provider = app.state.gateway.provider
        provider.embeddings = AsyncMock(return_value=[[0, 1]])
        payload = {"model": "embedding", "input": "text"}
        response = await client.post("/v1/embeddings", headers=ADMIN, json=payload)
        assert response.status_code == 502
        assert response.json()["code"] == "MODEL_DIMENSION_MISMATCH"
        provider.embeddings = AsyncMock(return_value=[[3, 4, 0]])
        redis.get = AsyncMock(side_effect=ConnectionError())
        redis.set = AsyncMock(side_effect=ConnectionError())
        redis.eval = AsyncMock(side_effect=ConnectionError())
        response = await client.post("/v1/embeddings", headers=ADMIN, json=payload)
        assert response.status_code == 200
        assert response.json()["data"][0]["cached"] is False


@pytest.mark.asyncio
async def test_rerank_order_and_contract():
    async with service() as (client, app, runtime, redis):
        payload = {
            "model": "reranker",
            "query": "отпуск",
            "documents": [
                {"id": "a", "text": "other"},
                {"id": "b", "text": "отпуск"},
                {"id": "c", "text": "отпуск"},
            ],
            "top_n": 2,
        }
        response = await client.post("/v1/rerank", headers=ADMIN, json=payload)
        validate(response.json(), "RerankResponse")
        rows = response.json()["results"]
        assert [row["id"] for row in rows] == ["b", "c"]
        assert [row["rank"] for row in rows] == [1, 2]
        assert [row["score"] for row in rows] == sorted([row["score"] for row in rows], reverse=True)


@pytest.mark.asyncio
async def test_all_disabled_and_unhealthy_readiness():
    async with service() as (client, app, runtime, redis):
        for model in app.state.registry.models.values():
            model.enabled = False
        for path, payload in [
            ("/v1/chat/completions", CHAT),
            ("/v1/chat/completions", {**CHAT, "stream": True}),
            ("/v1/embeddings", {"model": "embedding", "input": "x"}),
            ("/v1/rerank", {"model": "reranker", "query": "x", "documents": [{"id": "a", "text": "x"}]}),
        ]:
            response = await client.post(path, headers=ADMIN, json=payload)
            assert response.status_code == 503
            assert response.headers["Retry-After"] == "30"
        assert (await client.get("/readyz")).status_code == 503
        assert not runtime.calls
    runtime = Runtime()
    runtime.down = True
    async with service(runtime) as (client, app, runtime, redis):
        assert (await client.get("/readyz")).status_code == 503


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path", ["/v1/models", "/v1/usage", "/v1/chat/completions", "/v1/embeddings", "/v1/rerank"]
)
async def test_auth_dev_header_disabled(path):
    async with service(auth_dev_mode=False) as (client, app, runtime, redis):
        if path in {"/v1/models", "/v1/usage"}:
            response = await client.get(path, headers=ADMIN)
        else:
            response = await client.post(path, headers=ADMIN, json={})
        assert response.status_code == 401
        validate(response.json(), "Problem")
        assert response.headers["content-type"].startswith("application/problem+json")


@pytest.mark.asyncio
async def test_quota_unknown_model_validation_and_impersonation():
    async with service(rate_limit_rps=1) as (client, app, runtime, redis):
        assert (await client.post("/v1/chat/completions", headers=ADMIN, json=CHAT)).status_code == 200
        response = await client.post("/v1/chat/completions", headers=ADMIN, json=CHAT)
        assert response.status_code == 429
        assert response.headers["Retry-After"] == "1"
    async with service() as (client, app, runtime, redis):
        response = await client.post("/v1/chat/completions", headers=ADMIN, json={**CHAT, "model": "missing"})
        assert response.status_code == 404
        response = await client.post(
            "/v1/chat/completions", headers=ADMIN, json={**CHAT, "user": "someone-else"}
        )
        assert response.status_code == 403
        response = await client.post("/v1/chat/completions", headers=ADMIN, json={**CHAT, "max_tokens": 0})
        assert response.status_code == 422
        validate(response.json(), "Problem")
        response = await client.post(
            "/v1/chat/completions", headers=ADMIN, json={**CHAT, "model": "embedding"}
        )
        assert response.status_code == 422


@pytest.mark.asyncio
async def test_stream_failure_after_token_never_falls_back():
    async with service() as (client, app, runtime, redis):
        calls = []
        closed = []

        async def stream(model, payload):
            calls.append(model.id)
            try:
                yield chunk("first")
                raise ProviderError(True, "mid-stream failure")
            finally:
                closed.append(model.id)

        app.state.gateway.provider.stream = stream
        response = await client.post("/v1/chat/completions", headers=ADMIN, json={**CHAT, "stream": True})
        assert calls == ["primary"]
        assert closed == ["primary"]
        assert "MODEL_STREAM_INTERRUPTED" in response.text
        assert "[DONE]" not in response.text


@pytest.mark.asyncio
async def test_stream_cancellation_closes_upstream():
    async with service() as (client, app, runtime, redis):
        closed = asyncio.Event()
        waiting = asyncio.Event()

        async def upstream(model, payload):
            try:
                yield chunk("first")
                yield chunk("second")
                waiting.set()
                await asyncio.Event().wait()
            finally:
                closed.set()

        gateway = app.state.gateway
        gateway.provider.stream = upstream
        body, iterator = await gateway.open_stream(ChatRequest(**CHAT), "alice", "trace")

        async def consume():
            async for _ in body:
                pass

        task = asyncio.create_task(consume())
        await asyncio.wait_for(waiting.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert closed.is_set()
        assert app.state.usage.query("model")["items"][0]["requests"] == 1


@pytest.mark.asyncio
async def test_role_chunk_then_timeout_falls_back():
    async with service() as (client, app, runtime, redis):
        calls = []

        async def upstream(model, payload):
            calls.append(model.id)
            if model.id == "primary":
                yield {
                    **chunk(),
                    "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
                }
                raise ProviderError(True)
            yield chunk("backup one")
            yield chunk("backup two")

        app.state.gateway.provider.stream = upstream
        response = await client.post("/v1/chat/completions", headers=ADMIN, json={**CHAT, "stream": True})
        assert calls == ["primary", "backup"]
        assert "backup one" in response.text
        assert "[DONE]" in response.text


@pytest.mark.asyncio
async def test_ttft_deadline_closes_primary_before_fallback():
    async with service(ttft_seconds=0.01) as (client, app, runtime, redis):
        closed = asyncio.Event()
        calls = []

        async def upstream(model, payload):
            calls.append(model.id)
            if model.id == "primary":
                try:
                    await asyncio.Event().wait()
                finally:
                    closed.set()
            yield chunk("backup first")
            yield chunk("backup second")

        app.state.gateway.provider.stream = upstream
        response = await client.post("/v1/chat/completions", headers=ADMIN, json={**CHAT, "stream": True})
        assert response.status_code == 200
        assert calls == ["primary", "backup"]
        assert closed.is_set()
        assert "[DONE]" in response.text


@pytest.mark.asyncio
async def test_tei_paths_payloads_and_v1_base_url():
    def tei(request):
        assert request.url.host == "runtime"
        payload = json.loads(request.content)
        if request.url.path == "/embed":
            assert payload["inputs"] == ["text"]
            return httpx.Response(200, json=[[3, 4, 0]])
        assert request.url.path == "/rerank"
        assert payload["texts"] == ["text"]
        return httpx.Response(200, json=[{"index": 0, "score": 0.7}])

    config = [
        {"id": "embedding", "kind": "embedding", "runtime": "tei", "url": "http://runtime", "dimension": 3},
        {"id": "reranker", "kind": "rerank", "runtime": "tei", "url": "http://runtime"},
    ]
    async with service(tei, models_config=config) as (client, app, runtime, redis):
        response = await client.post(
            "/v1/embeddings", headers=ADMIN, json={"model": "embedding", "input": "text"}
        )
        assert response.status_code == 200
        response = await client.post(
            "/v1/rerank",
            headers=ADMIN,
            json={
                "model": "reranker",
                "query": "query",
                "documents": [{"id": "a", "text": "text"}],
            },
        )
        assert response.json()["results"][0]["rank"] == 1
        model = ModelConfig(id="alias", kind="chat", runtime="ollama", url="http://runtime/v1")
        assert (
            app.state.gateway.provider.url(model, "/v1/chat/completions")
            == "http://runtime/v1/chat/completions"
        )


@pytest.mark.asyncio
async def test_asgi_disconnect_cancels_before_first_token():
    async with service() as (client, app, runtime, redis):
        started = asyncio.Event()
        closed = asyncio.Event()

        async def upstream(model, payload):
            try:
                started.set()
                await asyncio.Event().wait()
                yield chunk("unreachable")
            finally:
                closed.set()

        app.state.gateway.provider.stream = upstream
        delivered = False

        async def receive():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {
                    "type": "http.request",
                    "body": json.dumps({**CHAT, "stream": True}).encode(),
                    "more_body": False,
                }
            await started.wait()
            return {"type": "http.disconnect"}

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/v1/chat/completions",
            "raw_path": b"/v1/chat/completions",
            "query_string": b"",
            "headers": [(b"content-type", b"application/json"), (b"x-dev-user", b"alice:admin:space-a")],
            "client": ("127.0.0.1", 1234),
            "server": ("gateway", 80),
        }
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(app(scope, receive, AsyncMock()), 1)
        assert closed.is_set()


@pytest.mark.asyncio
async def test_signed_act_token_audience_signature_and_expiry():
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode()
    claims = {"sub": "alice", "aud": "models", "exp": int(time.time()) + 60, "roles": ["admin"], "spaces": []}
    async with service(auth_dev_mode=False, act_keys={"key1": public}) as (client, app, runtime, redis):
        token = jwt.encode(claims, private, algorithm="EdDSA", headers={"kid": "key1"})
        response = await client.get("/v1/usage", headers={"X-Act-Token": token})
        assert response.status_code == 200
        for changed in [{**claims, "aud": "chat"}, {**claims, "exp": int(time.time()) - 60}]:
            invalid = jwt.encode(changed, private, algorithm="EdDSA", headers={"kid": "key1"})
            response = await client.get("/v1/models", headers={"X-Act-Token": invalid})
            assert response.status_code == 401
        other_key = Ed25519PrivateKey.generate()
        invalid = jwt.encode(claims, other_key, algorithm="EdDSA", headers={"kid": "key1"})
        assert (await client.get("/v1/models", headers={"X-Act-Token": invalid})).status_code == 401


@pytest.mark.asyncio
async def test_usage_timestamp_filters():
    async with service() as (client, app, runtime, redis):
        await client.post("/v1/chat/completions", headers=ADMIN, json=CHAT)
        future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        response = await client.get("/v1/usage", headers=ADMIN, params={"from": future})
        assert response.json()["items"] == []
        past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
        response = await client.get("/v1/usage", headers=ADMIN, params={"from": past})
        assert response.json()["items"][0]["requests"] == 1


def test_configuration_rejects_invalid_models():
    with pytest.raises(ValueError):
        ModelConfig(id="e", kind="embedding", runtime="mock", url="http://runtime")
    with pytest.raises(ValueError):
        ModelConfig(id="c", kind="chat", runtime="mock", url="http://user:secret@runtime")


@pytest.mark.asyncio
async def test_usage_outbox_schema_batch_and_retry_identity():
    schema = json.loads(
        (ROOT / "contracts/schemas/models.usage.recorded.v1.json").read_text(encoding="utf-8")
    )
    async with service() as (client, app, runtime, redis):
        for _ in range(3):
            await client.post("/v1/chat/completions", headers=ADMIN, json=CHAT)
        usage = app.state.usage
        assert len(usage.pending) == 3
        nc = type("Connection", (), {"is_closed": False})()
        js = type("JetStream", (), {})()
        js.publish = AsyncMock()
        nc.jetstream = lambda: js
        usage.nc = nc
        await usage.flush()
        assert js.publish.await_count == 3
        assert await redis.llen("models:outbox") == 0
        for call in js.publish.await_args_list:
            event = json.loads(call.args[1])
            assert event["type"] == "models.usage.recorded.v1"
            assert event["specversion"] == "1.0"
            Draft202012Validator(schema, format_checker=FormatChecker()).validate(event["data"])
            assert "messages" not in event["data"]
            assert call.kwargs["headers"]["Nats-Msg-Id"] == event["id"]
        await client.post("/v1/chat/completions", headers=ADMIN, json=CHAT)
        event_id = usage.pending[0]["event"]["id"]
        js.publish = AsyncMock(side_effect=OSError("bus down"))
        await usage.flush()
        item = json.loads(await redis.lindex("models:outbox", 0))
        assert item["event"]["id"] == event_id
        assert item["attempts"] == 1
        for _ in range(4):
            item["next_attempt"] = 0
            await redis.lset("models:outbox", 0, json.dumps(item))
            await usage.flush()
            raw = await redis.lindex("models:outbox", 0)
            if raw:
                item = json.loads(raw)
        assert await redis.llen("models:outbox") == 0
        assert await redis.llen("models:usage:dlq") == 1
