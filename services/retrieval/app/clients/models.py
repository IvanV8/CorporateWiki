import math

import httpx


class ModelsClient:
    """Thin local models-service client; forwards the act token and trace context."""

    def __init__(self, settings):
        self.settings = settings
        self.http = httpx.AsyncClient(base_url=settings.models_url, timeout=5)

    async def close(self):
        await self.http.aclose()

    async def embed(self, texts, model=None, headers=None):
        response = await self.http.post(
            "/v1/embeddings",
            json={"model": model or self.settings.embedding_model, "input": texts},
            headers=headers,
        )
        response.raise_for_status()
        data = sorted(response.json()["data"], key=lambda item: item["index"])
        if [item["index"] for item in data] != list(range(len(texts))):
            raise ValueError("Invalid embedding indices")
        vectors = [item["embedding"] for item in data]
        for vector in vectors:
            if not 256 <= len(vector) <= 4096 or not all(math.isfinite(x) for x in vector):
                raise ValueError("Invalid embedding")
            if not any(vector):
                raise ValueError("Zero embedding")
        return vectors

    async def rerank(self, query, hits, top_n, headers=None):
        response = await self.http.post(
            "/v1/rerank",
            json={
                "model": self.settings.rerank_model,
                "query": query,
                "documents": [
                    {"id": hit["chunk_id"], "text": hit["text"][:8000]}
                    for hit in hits
                ],
                "top_n": top_n,
            },
            headers=headers,
        )
        response.raise_for_status()
        payload = response.json()
        results = payload.get("results", payload.get("data"))
        if not isinstance(results, list):
            raise ValueError("Invalid rerank response")
        hits_by_id = {hit["chunk_id"]: hit for hit in hits}
        seen, ranked = set(), []
        for result in results:
            chunk_id = result["id"]
            score = result.get("relevance_score", result.get("score"))
            if (
                not isinstance(chunk_id, str) or chunk_id not in hits_by_id or chunk_id in seen
                or not isinstance(score, (float, int)) or not math.isfinite(score)
                or not 0 <= score <= 1
            ):
                raise ValueError("Invalid rerank item")
            seen.add(chunk_id)
            ranked.append({**hits_by_id[chunk_id], "score_rerank": score})
        if len(ranked) != min(top_n, len(hits)):
            raise ValueError("Incomplete rerank result")
        return sorted(ranked, key=lambda hit: -hit["score_rerank"])
