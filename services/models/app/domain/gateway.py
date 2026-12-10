import asyncio
import json
import math
import time
from contextlib import aclosing

import structlog
from pydantic import ValidationError

from app.domain.errors import GatewayError, ProviderError, unavailable
from app.domain.responses import Completion

logger = structlog.get_logger()


def tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


def content(chunk):
    return "".join(choice.get("delta", {}).get("content") or "" for choice in chunk.get("choices", []))


log = structlog.get_logger()


class Gateway:
    def __init__(self, settings, provider, registry, storage, usage, metrics):
        self.settings = settings
        self.provider = provider
        self.registry = registry
        self.storage = storage
        self.usage = usage
        self.metrics = metrics

    def payload(self, request, user):
        return {**request.model_dump(exclude={"fallback"}, exclude_none=True), "user": user}

    def timeout(self, timeout_ms):
        return (
            min(self.settings.total_timeout_seconds, timeout_ms / 1000)
            if timeout_ms
            else self.settings.total_timeout_seconds
        )

    async def chat(self, request, user, trace_id, timeout_ms=None):
        started = time.monotonic()
        try:
            async with asyncio.timeout(self.timeout(timeout_ms)):
                for model in self.registry.candidates(request):
                    if not self.registry.enabled(model):
                        continue
                    try:
                        result = await self.provider.chat(model, self.payload(request, user))
                    except ProviderError as exc:
                        if not exc.retryable:
                            raise GatewayError(502, "MODEL_PROVIDER_ERROR", str(exc)) from None
                        continue
                    fallback = model.id != request.model
                    result["model_fallback_used"] = fallback
                    result["model"] = model.id
                    try:
                        result = Completion.model_validate(result).model_dump(exclude_none=True)
                        prompt = result["usage"]["prompt_tokens"]
                        completion = result["usage"]["completion_tokens"]
                    except ValidationError:
                        raise GatewayError(
                            502, "MODEL_PROVIDER_ERROR", "Invalid completion response"
                        ) from None
                    self.usage.record(
                        model=model.id,
                        kind="chat",
                        user=user,
                        trace_id=trace_id,
                        prompt=prompt,
                        completion=completion,
                        duration=(time.monotonic() - started) * 1000,
                        fallback=fallback,
                    )
                    return result
        except TimeoutError:
            pass
        raise unavailable()

    async def open_stream(self, request, user, trace_id, timeout_ms=None):
        started = time.monotonic()
        deadline = started + self.timeout(timeout_ms)
        for model in self.registry.candidates(request):
            if not self.registry.enabled(model):
                continue
            iterator = self.provider.stream(model, self.payload(request, user))
            buffered = []
            transferred = False
            try:
                # TTFT is per candidate; the total deadline includes every attempt.
                first_deadline = min(deadline, time.monotonic() + self.settings.ttft_seconds)
                async with asyncio.timeout_at(first_deadline):
                    async for chunk in iterator:
                        buffered.append(chunk)
                        if content(chunk):
                            ttft = (time.monotonic() - started) * 1000
                            transferred = True
                            return (
                                self.stream_body(
                                    iterator,
                                    buffered,
                                    model,
                                    request,
                                    user,
                                    trace_id,
                                    started,
                                    deadline,
                                    ttft,
                                ),
                                iterator,
                            )
                        if len(buffered) > 128:
                            raise ProviderError(False, "Too many chunks without a token")
                    raise ProviderError(True, "Runtime returned no tokens")
            except (ProviderError, TimeoutError) as exc:
                if isinstance(exc, ProviderError) and not exc.retryable:
                    raise GatewayError(502, "MODEL_PROVIDER_ERROR", str(exc)) from None
                if time.monotonic() >= deadline:
                    break
            finally:
                if not transferred:
                    await iterator.aclose()
        raise unavailable()

    async def stream_body(self, iterator, buffered, model, request, user, trace_id, started, deadline, ttft):
        fallback = model.id != request.model
        prompt = sum(tokens(message.content) for message in request.messages)
        completion_text = "".join(content(chunk) for chunk in buffered)
        upstream_usage = {}
        cancelled = False
        last = None

        def encode(chunk):
            return ("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode()

        try:
            async with aclosing(iterator), asyncio.timeout_at(deadline):
                for chunk in buffered:
                    if last is not None:
                        yield encode(last)
                    last = chunk
                async for chunk in iterator:
                    completion_text += content(chunk)
                    upstream_usage = chunk.get("usage") or upstream_usage
                    if last is not None:
                        yield encode(last)
                    last = chunk
                if last is not None:
                    yield encode({**last, "model_fallback_used": fallback})
                yield b"data: [DONE]\n\n"
        except (asyncio.CancelledError, GeneratorExit):
            cancelled = True
            raise
        except (ProviderError, TimeoutError):
            # The first token was already selected: never restart another model.
            logger.warning("model_stream_failed", trace_id=trace_id, model=model.id)
            if last is not None:
                yield encode(last)
            yield encode(
                {
                    "type": "urn:problem:model_stream_interrupted",
                    "status": 503,
                    "title": "Model stream interrupted",
                    "code": "MODEL_STREAM_INTERRUPTED",
                    "trace_id": trace_id,
                }
            )
        finally:
            await iterator.aclose()
            logger.info("model_stream_closed", cancelled=cancelled, trace_id=trace_id, model=model.id)
            self.usage.record(
                model=model.id,
                kind="chat",
                user=user,
                trace_id=trace_id,
                prompt=upstream_usage.get("prompt_tokens", prompt),
                completion=upstream_usage.get("completion_tokens", tokens(completion_text)),
                ttft=ttft,
                duration=(time.monotonic() - started) * 1000,
                fallback=fallback,
            )

    def vector(self, raw, dimension, normalize):
        if not isinstance(raw, list) or len(raw) != dimension:
            raise GatewayError(502, "MODEL_DIMENSION_MISMATCH", "Runtime returned wrong vector dimension")
        try:
            vector = [float(value) for value in raw]
        except (ValueError, TypeError, OverflowError):
            raise GatewayError(502, "MODEL_PROVIDER_ERROR", "Invalid embedding values") from None
        norm = math.hypot(*vector)
        if not all(math.isfinite(value) for value in vector) or not math.isfinite(norm) or norm == 0:
            raise GatewayError(502, "MODEL_PROVIDER_ERROR", "Invalid or zero embedding vector")
        return [value / norm for value in vector] if normalize else vector

    async def embeddings(self, request, user, trace_id):
        started = time.monotonic()
        texts = [request.input] if isinstance(request.input, str) else request.input
        if len(texts) > 128:
            raise GatewayError(422, "BATCH_LIMIT_EXCEEDED", "Embedding batch limit is 128")
        if sum(len(text.encode()) for text in texts) > 256 * 1024:
            raise GatewayError(413, "PAYLOAD_TOO_LARGE", "Embedding input exceeds 256 KiB")
        model = self.registry.select(request.model, "embedding")
        if not self.registry.enabled(model):
            raise unavailable()
        if len(texts) > model.max_batch:
            raise GatewayError(422, "BATCH_LIMIT_EXCEEDED", "Model batch limit exceeded")
        cached = await asyncio.gather(
            *(self.storage.get(self.storage.embedding_key(model.id, text)) for text in texts)
        )
        vectors = [None] * len(texts)
        misses = []
        for index, value in enumerate(cached):
            # Raw vectors are cached so normalize=false and true never poison each other.
            if isinstance(value, dict) and value.get("truncate") == request.truncate:
                try:
                    vectors[index] = self.vector(value["vector"], model.dimension, request.normalize)
                except (GatewayError, KeyError):
                    pass
            if vectors[index] is None:
                misses.append(index)
        if misses:
            try:
                async with asyncio.timeout(self.settings.total_timeout_seconds):
                    raw = await self.provider.embeddings(model, [texts[i] for i in misses], request.truncate)
            except (ProviderError, TimeoutError):
                raise unavailable() from None
            if len(raw) != len(misses):
                raise GatewayError(502, "MODEL_PROVIDER_ERROR", "Embedding count mismatch")
            for index, vector in zip(misses, raw, strict=True):
                raw_vector = self.vector(vector, model.dimension, False)
                vectors[index] = self.vector(raw_vector, model.dimension, request.normalize)
                await self.storage.put(
                    self.storage.embedding_key(model.id, texts[index]),
                    {"vector": raw_vector, "truncate": request.truncate},
                    self.settings.embedding_ttl_seconds,
                )
        missing = set(misses)
        hits = len(texts) - len(misses)
        prompt = sum(tokens(texts[index]) for index in misses)
        self.metrics.cache_hits.inc(hits)
        self.usage.record(
            model=model.id,
            kind="embedding",
            user=user,
            trace_id=trace_id,
            prompt=prompt,
            cached=sum(tokens(texts[i]) for i in range(len(texts)) if i not in missing),
            items=len(texts),
            duration=(time.monotonic() - started) * 1000,
        )
        return {
            "model": model.id,
            "data": [
                {"index": index, "embedding": vector, "cached": index not in missing}
                for index, vector in enumerate(vectors)
            ],
            "usage": {"prompt_tokens": prompt, "cache_hits": hits},
        }

    async def rerank(self, request, user, trace_id):
        started = time.monotonic()
        model = self.registry.select(request.model, "rerank")
        if not self.registry.enabled(model):
            raise unavailable()
        if len(request.documents) > model.max_batch:
            raise GatewayError(422, "BATCH_LIMIT_EXCEEDED", "Model batch limit exceeded")
        try:
            async with asyncio.timeout(self.settings.total_timeout_seconds):
                rows = await self.provider.rerank(model, request.model_dump(exclude_none=True))
        except (ProviderError, TimeoutError) as exc:
            log.warning("rerank_provider_failed", error=f"{type(exc).__name__}: {exc}")
            raise unavailable() from None
        result = []
        seen = set()
        try:
            for row in rows:
                index = row["index"]
                score = float(row["score"])
                if type(index) is not int or not 0 <= index < len(request.documents) or index in seen:
                    raise ValueError("Invalid rerank index")
                if not math.isfinite(score):
                    raise ValueError("Invalid score")
                seen.add(index)
                item = {"id": request.documents[index].id, "index": index, "score": score}
                if request.return_documents:
                    item["document"] = request.documents[index].model_dump()
                result.append(item)
        except (KeyError, ValueError, TypeError):
            raise GatewayError(502, "MODEL_PROVIDER_ERROR", "Invalid rerank response") from None
        result.sort(key=lambda item: (-item["score"], item["index"]))
        result = [{**item, "rank": rank} for rank, item in enumerate(result[: request.top_n], 1)]
        self.usage.record(
            model=model.id,
            kind="rerank",
            user=user,
            trace_id=trace_id,
            prompt=tokens(request.query) + sum(tokens(doc.text) for doc in request.documents),
            items=len(request.documents),
            duration=(time.monotonic() - started) * 1000,
        )
        return {"model": model.id, "results": result}
