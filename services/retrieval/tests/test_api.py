import httpx
import pytest
from conftest import (
    ADMIN,
    CONTRACT,
    OUTSIDER,
    READER,
    assert_problem,
    assert_response,
    chunk,
    namespace,
    search,
)

from app.config import Settings
from app.main import create_app


def test_operation_ids_exact():
    app = create_app(Settings(events_enabled=False))
    expected = {
        (path, method.upper()): operation["operationId"]
        for path, spec in CONTRACT["paths"].items()
        for method, operation in spec.items()
        if method in {"get", "post", "delete"}
    }
    actual = {
        (path, method.upper()): operation["operationId"]
        for path, spec in app.openapi()["paths"].items()
        for method, operation in spec.items()
        if method in {"get", "post", "delete"}
    }
    assert actual == expected
    assert len(expected) == 12
    assert app.openapi_url == "/openapi.json"
    assert app.docs_url is None
    assert app.redoc_url is None


@pytest.mark.asyncio
async def test_openapi_available():
    app = create_app(Settings(auth_dev_mode=False, events_enabled=False))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/openapi.json")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == app.openapi()
    assert set(response.json()["paths"]) == set(CONTRACT["paths"])


@pytest.mark.asyncio
async def test_production_ignores_dev_header():
    app = create_app(Settings(auth_dev_mode=False, events_enabled=False))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/v1/search", headers=ADMIN, json={"query": "отпуск"})
    assert_problem(response, 401)


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path", [
    ("post", "/v1/search"), ("post", "/v1/playground"),
    ("get", "/v1/index/namespaces"), ("post", "/v1/index/namespaces"),
    ("delete", "/v1/index/namespaces/unknown"),
    ("post", "/v1/index/namespaces/unknown/chunks:batchUpsert"),
    ("post", "/v1/index/namespaces/unknown/chunks:delete"),
    ("post", "/v1/index/namespaces/unknown:swap"),
    ("get", "/v1/index/namespaces/unknown/stats"), ("post", "/v1/index/reindex-hint"),
])
async def test_all_protected_routes_require_auth(method, path):
    app = create_app(Settings(auth_dev_mode=False, events_enabled=False))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.request(method, path, json={})
    assert_problem(response, 401)


async def test_health_readiness_metrics(api):
    assert (await api[0].get("/healthz")).status_code == 200
    assert (await api[0].get("/readyz")).status_code == 200
    assert b"retrieval_http_requests_total" in (await api[0].get("/metrics")).content


async def test_namespace_lifecycle(api):
    client = api[0]
    name = await namespace(api, chunks=[chunk("a")])
    response = await client.get("/v1/index/namespaces?alias=space-hr", headers=READER)
    assert_response(response, "/v1/index/namespaces", "get")
    assert len(response.json()["items"]) == 1
    assert (await client.get("/v1/index/namespaces", headers=OUTSIDER)).json()["items"] == []
    response = await client.get(f"/v1/index/namespaces/{name}/stats", headers=READER)
    assert_response(response, "/v1/index/namespaces/{namespace}/stats", "get")
    assert response.json()["chunk_count"] == 1
    assert_problem(await client.get(f"/v1/index/namespaces/{name}/stats", headers=OUTSIDER), 404)
    assert_problem(await client.delete(f"/v1/index/namespaces/{name}", headers=ADMIN), 409)
    newer = await namespace(api, generation="two", chunks=[chunk("b")])
    response = await client.delete(f"/v1/index/namespaces/{name}", headers=ADMIN)
    assert_response(response, "/v1/index/namespaces/{namespace}", "delete", 202)
    assert_problem(await client.post(f"/v1/index/namespaces/{newer}:swap", headers=ADMIN,
                                    json={"alias": "space-finance"}), 422)


async def test_upsert_idempotent_namespace_and_soft_delete(api):
    client = api[0]
    name = await namespace(api, chunks=[chunk("a")])
    payload = {"embedding_model": "bge-m3", "chunks": [chunk("a")]}
    response = await client.post(f"/v1/index/namespaces/{name}/chunks:batchUpsert",
                                 headers=ADMIN, json=payload)
    assert_response(response, "/v1/index/namespaces/{namespace}/chunks:batchUpsert", "post")
    assert response.json()["upserted"] == 1
    stats = (await client.get(f"/v1/index/namespaces/{name}/stats", headers=READER)).json()
    assert stats["chunk_count"] == 1
    other = await namespace(api, generation="other", active=False)
    assert_problem(await client.post(f"/v1/index/namespaces/{other}/chunks:batchUpsert",
                                     headers=ADMIN, json=payload), 422, "CHUNK_NAMESPACE_MISMATCH")
    response = await client.post(f"/v1/index/namespaces/{name}/chunks:delete", headers=ADMIN,
                                 json={"document_id": "doc-1"})
    assert_response(response, "/v1/index/namespaces/{namespace}/chunks:delete", "post")
    assert response.json()["deleted"] == 1
    assert (await search(api))["results"] == []


async def test_scope_and_acl_in_all_stages(api):
    await namespace(api, chunks=[
        chunk("public"), chunk("restricted", document="restricted", acl=["secret"]),
    ])
    await namespace(api, space="finance", chunks=[chunk("foreign", space="finance")])
    for spaces in (None, ["hr", "finance"], ["finance"]):
        body = {"space_ids": spaces} if spaces is not None else {}
        for mode in ("lexical", "vector", "hybrid"):
            result = await search(api, mode=mode, **body)
            ids = {h["chunk_id"] for h in result["results"]}
            assert ids <= {"public"}
            assert result["acl_scope"] == ([] if spaces == ["finance"] else ["hr"])
    response = await api[0].post("/v1/playground", headers=ADMIN,
                                 json={"query": "отпуск", "cache": False})
    assert_response(response, "/v1/playground", "post")
    assert set(response.json()["stages"]) == {"vector", "lexical", "fused", "reranked"}
    assert all("restricted" not in {h["chunk_id"] for h in stage}
               for stage in response.json()["stages"].values())
    assert_problem(await api[0].post("/v1/playground", headers=READER,
                                    json={"query": "отпуск"}), 403)


async def test_rerank_degradation_threshold_and_lexical(api):
    await namespace(api, chunks=[
        chunk("a", text="Термостат регулирует температуру."),
        chunk("b", document="doc-2", text="Отпуск предоставляется работнику."),
    ])
    result = await search(api, query="термостат", mode="lexical", rerank={"enabled": False})
    assert result["results"][0]["chunk_id"] == "a"
    result = await search(api, query="термостат", mode="vector", rerank={"threshold": 0.5})
    assert [h["chunk_id"] for h in result["results"]] == ["a"]
    api[1].fail_rerank = True
    failed = await search(api, rerank={"enabled": True})
    disabled = await search(api, rerank={"enabled": False})
    assert [h["chunk_id"] for h in failed["results"]] == [h["chunk_id"] for h in disabled["results"]]
    assert failed["timings"]["degraded"] is True
    api[1].fail_embed = True
    assert (await search(api))["results"]


async def test_cache_acl_invalidation_and_no_text(api):
    await namespace(api, chunks=[chunk("a")])
    first = await search(api, cache=True)
    second = await search(api, cache=True)
    assert first["cache_hit"] is False and second["cache_hit"] is True
    response = await api[0].post("/v1/index/reindex-hint", headers=ADMIN,
                                 json={"document_id": "doc-1", "acl": ["secret"]})
    assert_response(response, "/v1/index/reindex-hint", "post", 202)
    assert (await search(api, cache=True))["results"] == []
    assert (await search(api, headers={"X-Dev-User": "another:secret:hr"},
                         include_text=False))["results"][0].get("text") is None


async def test_deadline_and_validation(api):
    response = await api[0].post("/v1/search", headers={**READER, "X-Timeout-Ms": "1"},
                                 json={"query": "отпуск"})
    assert_problem(response, 503, "DEADLINE_EXCEEDED")
    for body in ({}, {"query": ""}, {"query": "a", "rerank": {"top_n": 101}}):
        assert_problem(await api[0].post("/v1/search", headers=READER, json=body), 422)
    assert_problem(await api[0].post("/v1/search", headers={**READER, "X-Timeout-Ms": "0"},
                                    json={"query": "a"}), 422)
    await namespace(api, chunks=[chunk("a")])
    api[1].delay = 0.1
    response = await api[0].post("/v1/search", headers={**READER, "X-Timeout-Ms": "20"},
                                 json={"query": "отпуск", "cache": False})
    assert_problem(response, 503, "DEADLINE_EXCEEDED")


async def test_document_limit_and_neighbors_acl(api):
    await namespace(api, chunks=[
        chunk(str(i), ordinal=i, acl=["secret"] if i == 2 else []) for i in range(6)
    ])
    result = await search(api, max_chunks_per_document=3)
    assert len(result["results"]) == 3
    assert [h["rank"] for h in result["results"]] == [1, 2, 3]
    assert "2" not in {h["chunk_id"] for h in result["results"]}

@pytest.mark.asyncio
async def test_valid_jwt_and_invalid_signature():
    import time

    import jwt
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.domain.search import SearchService

    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()
    settings = Settings(auth_dev_mode=False, events_enabled=False, act_keys={"test": public})
    app = create_app(settings)
    app.state.search = SearchService(None, None, None, settings)
    claims = {
        "sub": "reader", "roles": ["employee"], "spaces": [], "groups": ["group"],
        "aud": "retrieval", "iss": "access", "iat": int(time.time()),
        "exp": int(time.time())+60,
    }
    token = jwt.encode(claims, private, algorithm="EdDSA", headers={"kid": "test"})
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post("/v1/search", headers={"X-Act-Token": token},
                                     json={"query": "отпуск"})
        assert_response(response, "/v1/search", "post")
        assert response.json()["acl_scope"] == []
        wrong = jwt.encode(claims, Ed25519PrivateKey.generate(),
                           algorithm="EdDSA", headers={"kid": "test"})
        assert_problem(await client.post("/v1/search", headers={"X-Act-Token": wrong},
                                         json={"query": "отпуск"}), 401)
        wrong_audience = jwt.encode({**claims, "aud": "documents"}, private,
                                    algorithm="EdDSA", headers={"kid": "test"})
        assert_problem(await client.post("/v1/search",
                                         headers={"X-Act-Token": wrong_audience},
                                         json={"query": "отпуск"}), 401)


@pytest.mark.parametrize("method,path,body", [
    ("delete", "/v1/index/namespaces/missing", None),
    ("get", "/v1/index/namespaces/missing/stats", None),
    ("post", "/v1/index/namespaces/missing/chunks:batchUpsert",
     {"embedding_model": "bge-m3", "chunks": []}),
    ("post", "/v1/index/namespaces/missing/chunks:delete", {"document_id": "doc"}),
    ("post", "/v1/index/namespaces/missing:swap", {"alias": "space-hr"}),
])
async def test_missing_namespace_and_forbidden_mutations(api, method, path, body):
    response = await api[0].request(method, path, headers=ADMIN, json=body)
    assert_problem(response, 404, "NAMESPACE_NOT_FOUND")
    if method != "get":
        response = await api[0].request(method, path, headers=READER, json=body)
        assert_problem(response, 403)


@pytest.mark.parametrize("path", [
    "/v1/playground", "/v1/index/namespaces", "/v1/index/reindex-hint",
    "/v1/index/namespaces/missing:swap",
    "/v1/index/namespaces/missing/chunks:delete",
    "/v1/index/namespaces/missing/chunks:batchUpsert",
])
async def test_invalid_operation_body(api, path):
    assert_problem(await api[0].post(path, headers=ADMIN, json={}), 422)
