import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.api.auth import Principal
from app.api.schemas import SearchRequest
from app.config import Settings
from app.domain.ranking import cache_key, fuse, limit_hits, public_hits
from app.domain.search import SearchService

ROOT = Path(__file__).resolve().parents[3]


def test_real_example_and_fusion():
    example = json.loads((ROOT / "contracts/examples/search-hybrid.json").read_text(encoding="utf-8"))
    body = SearchRequest.model_validate(example["request"])
    hits = example["response"]["results"]
    fused = fuse(hits, list(reversed(hits)))
    assert len(fused) == 2
    assert all(abs(hit["score_fused"]-(1/61+1/62)) < 1e-12 for hit in fused)
    public = public_hits(limit_hits(fused+fused, body.top_k, 1), include_text=False)
    assert len(public) == 1 and public[0]["rank"] == 1
    assert "text" not in public[0]
    assert "namespace_id" not in public[0]


def test_dedupe_and_per_document():
    hits = [
        {"chunk_id": "a", "document_id": "one"},
        {"chunk_id": "b", "document_id": "one"},
        {"chunk_id": "c", "document_id": "two"},
    ]
    assert [h["chunk_id"] for h in limit_hits(hits+hits, 3, 1)] == ["a", "c"]
    assert len(fuse(hits+hits, hits)) == 3


def test_cache_key_includes_complete_scope_and_options():
    body = SearchRequest(query="отпуск")
    key = cache_key(body, ["hr"], ["reader", "group-a"], 1)
    assert key != cache_key(body, ["hr"], ["reader", "group-b"], 1)
    assert key != cache_key(body, ["hr"], ["reader", "group-a"], 2)
    assert key != cache_key(body.model_copy(update={"include_text": False}),
                            ["hr"], ["reader", "group-a"], 1)
    assert key == cache_key(body, ["hr"], ["group-a", "reader"], 1)


def test_updated_contract_limits():
    assert SearchRequest(query="a").rerank.top_n == 30
    assert SearchRequest(query="a", rerank={"top_n": 100}).rerank.top_n == 100
    with pytest.raises(ValidationError):
        SearchRequest(query="a", rerank={"top_n": 101})


@pytest.mark.asyncio
async def test_empty_scope_never_queries_dependencies():
    service = SearchService(None, None, None, Settings())
    body = SearchRequest(query="отпуск", space_ids=["foreign"])
    result = await service.search(body, Principal("reader", ("employee",), ("hr",)))
    assert result["results"] == [] and result["acl_scope"] == []
    assert result["timings"]["total_ms"] >= 0
