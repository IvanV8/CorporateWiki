import asyncio
import json
import math
from collections.abc import AsyncIterator

import anyio
import httpx

from app.config import ModelConfig
from app.domain.errors import ProviderError


class HTTPProvider:
    """Only configured runtime URLs; redirects and environment proxies are disabled."""

    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    @staticmethod
    def url(model: ModelConfig, path: str) -> str:
        base = model.url.rstrip("/")
        if base.endswith("/v1") and path.startswith("/v1/"):
            return base + path[3:]
        return base + path

    @staticmethod
    def check(response: httpx.Response):
        if not response.is_success:
            raise ProviderError(response.status_code >= 500,
                                f"Runtime returned status {response.status_code}")

    async def health(self, model: ModelConfig) -> bool:
        path = "/health" if model.runtime in {"vllm", "tei"} else "/v1/models"
        try:
            response = await self.client.get(self.url(model, path), timeout=2)
            return response.is_success
        except httpx.HTTPError:
            return False

    async def post(self, model: ModelConfig, path: str, payload: dict) -> dict | list:
        try:
            response = await self.client.post(self.url(model, path), json=payload)
            self.check(response)
            return response.json()
        except httpx.TimeoutException:
            raise ProviderError(True, "Runtime timeout") from None
        except httpx.HTTPError:
            raise ProviderError(True, "Runtime connection failed") from None
        except (ValueError, TypeError):
            raise ProviderError(False, "Invalid runtime JSON") from None

    async def chat(self, model: ModelConfig, payload: dict) -> dict:
        result = await self.post(model, "/v1/chat/completions", {**payload, "model": model.id})
        if not isinstance(result, dict):
            raise ProviderError(False, "Invalid chat response")
        return result

    async def stream(self, model: ModelConfig, payload: dict) -> AsyncIterator[dict]:
        try:
            request = self.client.build_request("POST", self.url(model, "/v1/chat/completions"),
                                                json={**payload, "model": model.id, "stream": True})
            response = await self.client.send(request, stream=True)
            try:
                self.check(response)
                data = []
                async for line in response.aiter_lines():
                    if line.startswith("data:"):
                        data.append(line[5:].lstrip())
                    elif not line and data:
                        raw = "\n".join(data)
                        data = []
                        if raw == "[DONE]":
                            return
                        chunk = json.loads(raw)
                        if not isinstance(chunk, dict) or chunk.get("object") != "chat.completion.chunk":
                            raise ProviderError(False, "Invalid SSE chunk")
                        choices = chunk.get("choices")
                        if not isinstance(choices, list) or any(
                            not isinstance(choice, dict) or not isinstance(choice.get("delta"), dict)
                            or not isinstance(choice["delta"].get("content", ""), (str, type(None)))
                            for choice in choices
                        ):
                            raise ProviderError(False, "Invalid SSE choices")
                        yield chunk
                raise ProviderError(True, "Runtime stream ended before [DONE]")
            finally:
                with anyio.CancelScope(shield=True):
                    await response.aclose()
        except asyncio.CancelledError:
            raise
        except httpx.TimeoutException:
            raise ProviderError(True, "Runtime stream timeout") from None
        except httpx.HTTPError:
            raise ProviderError(True, "Runtime stream connection failed") from None
        except (ValueError, TypeError):
            raise ProviderError(False, "Invalid runtime SSE") from None

    async def embeddings(self, model: ModelConfig, texts: list[str], truncate: bool) -> list[list[float]]:
        if model.runtime == "tei":
            result = await self.post(model, "/embed", {"inputs": texts, "truncate": truncate})
            if not isinstance(result, list):
                raise ProviderError(False, "Invalid TEI embeddings")
            return result
        result = await self.post(model, "/v1/embeddings", {
            "model": model.id, "input": texts, "normalize": False, "truncate": truncate,
        })
        try:
            rows = sorted(result["data"], key=lambda row: row["index"])
            if [row["index"] for row in rows] != list(range(len(texts))):
                raise ValueError("Invalid embedding indexes")
            return [row["embedding"] for row in rows]
        except (KeyError, TypeError, ValueError):
            raise ProviderError(False, "Invalid embeddings response") from None

    async def rerank(self, model: ModelConfig, payload: dict) -> list[dict]:
        if model.runtime == "tei":
            result = await self.post(model, "/rerank", {
                "query": payload["query"], "texts": [doc["text"] for doc in payload["documents"]],
                "return_text": False, "truncate": True,
            })
            if not isinstance(result, list):
                raise ProviderError(False, "Invalid TEI rerank response")
            return result
        result = await self.post(model, "/v1/rerank", {**payload, "model": model.id})
        try:
            rows = result["results"]
            documents = payload.get("documents", [])
            scored = []
            for row in rows:
                index = row.get("index")
                score = row.get("relevance_score", row.get("score"))
                if not isinstance(index, int) or not 0 <= index < len(documents):
                    raise ValueError("Invalid rerank index")
                if not isinstance(score, (int, float)):
                    raise ValueError("Invalid rerank score")
                # llama.cpp returns raw logits; contract requires 0..1.
                value = float(score)
                if not 0.0 <= value <= 1.0:
                    value = 1.0 / (1.0 + math.exp(-value))
                scored.append({"id": documents[index]["id"], "index": index, "score": value})
            scored.sort(key=lambda row: -row["score"])
            top_n = payload.get("top_n")
            if isinstance(top_n, int) and top_n > 0:
                scored = scored[:top_n]
            return [
                {**row, "rank": position}
                for position, row in enumerate(scored, 1)
            ]
        except (KeyError, TypeError, ValueError):
            raise ProviderError(False, "Invalid rerank response") from None
