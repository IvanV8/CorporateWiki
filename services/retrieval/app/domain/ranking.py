import json
from collections import Counter
from copy import deepcopy
from hashlib import sha256

RRF_K = 60


def fuse(vector, lexical):
    merged = {}
    for channel, hits in (("vector", vector), ("lexical", lexical)):
        seen = set()
        for rank, hit in enumerate(hits, 1):
            chunk_id = hit["chunk_id"]
            if chunk_id in seen:
                continue
            seen.add(chunk_id)
            item = merged.setdefault(chunk_id, {**hit, "score_fused": 0.0})
            item["score_fused"] += 1 / (RRF_K + rank)
            if f"score_{channel}" in hit:
                item[f"score_{channel}"] = hit[f"score_{channel}"]
    return sorted(merged.values(), key=lambda hit: (-hit["score_fused"], hit["chunk_id"]))


def limit_hits(hits, top_k, per_document):
    counts, seen, selected = Counter(), set(), []
    for hit in hits:
        if hit["chunk_id"] in seen or counts[hit["document_id"]] >= per_document:
            continue
        seen.add(hit["chunk_id"])
        counts[hit["document_id"]] += 1
        selected.append(hit)
        if len(selected) == top_k:
            break
    return selected


def public_hits(hits, include_text=True):
    allowed = {
        "chunk_id", "document_id", "version_id", "space_id", "ordinal", "heading_path",
        "text", "anchor", "page_from", "page_to", "char_start", "char_end", "score_vector",
        "score_lexical", "score_fused", "score_rerank",
    }
    return [
        {
            **{k: v for k, v in hit.items() if k in allowed and v is not None
               and (include_text or k != "text")},
            "score_fused": hit.get("score_fused", 0.0),
            "rank": rank,
        }
        for rank, hit in enumerate(deepcopy(hits), 1)
    ]


def cache_key(request, spaces, principal, revision, playground=False):
    payload = {
        "request": request.model_dump(mode="json"), "spaces": sorted(spaces),
        "principal": sorted(principal), "revision": revision, "playground": playground,
    }
    return "retrieval:search:" + sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
