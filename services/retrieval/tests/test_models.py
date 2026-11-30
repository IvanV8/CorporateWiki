import httpx
import pytest
import respx

from app.clients.models import ModelsClient
from app.config import Settings


@respx.mock
async def test_local_models_wire_format():
    models = ModelsClient(Settings())
    try:
        respx.post("http://localhost:8090/v1/embeddings").mock(return_value=httpx.Response(
            200, json={"data": [{"index": 0, "embedding": [1.0]+[0.0]*1023}]}
        ))
        assert len((await models.embed(["отпуск"]))[0]) == 1024
        respx.post("http://localhost:8090/v1/rerank").mock(return_value=httpx.Response(
            200, json={"results": [{"index": 1, "relevance_score": 0.9},
                                    {"index": 0, "relevance_score": 0.1}]}
        ))
        hits = [{"chunk_id": "a", "text": "a"}, {"chunk_id": "b", "text": "b"}]
        assert [h["chunk_id"] for h in await models.rerank("q", hits, 2)] == ["b", "a"]
    finally:
        await models.close()


@respx.mock
async def test_malformed_model_result_rejected():
    models = ModelsClient(Settings())
    try:
        respx.post("http://localhost:8090/v1/rerank").mock(return_value=httpx.Response(
            200, json={"results": [{"index": 42, "relevance_score": 0.9}]}
        ))
        with pytest.raises(ValueError):
            await models.rerank("q", [{"text": "a"}], 1)
    finally:
        await models.close()
