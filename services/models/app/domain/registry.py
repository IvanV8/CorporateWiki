import asyncio

from app.domain.errors import GatewayError, unavailable


class Registry:
    def __init__(self, settings, provider, storage):
        self.models = {model.id: model for model in settings.models_config}
        self.provider = provider
        self.storage = storage

    def select(self, model_id: str, kind: str):
        model = self.models.get(model_id)
        if model is None:
            raise GatewayError(404, "MODEL_NOT_FOUND", "Unknown model")
        if model.kind != kind:
            raise GatewayError(422, "MODEL_KIND_MISMATCH", "Model does not support this operation")
        return model

    @staticmethod
    def enabled(model):
        return model.enabled and model.status not in {"down", "loading"}

    async def status(self, model):
        if not self.enabled(model):
            return model.status if model.enabled else "down"
        key = f"model:status:{model.id}"
        cached = await self.storage.get(key)
        if isinstance(cached, str) and cached in {"ready", "down", "degraded", "loading"}:
            return cached
        value = model.status if await self.provider.health(model) else "down"
        await self.storage.put(key, value, 10)
        return value

    async def listing(self):
        models = list(self.models.values())
        statuses = await asyncio.gather(*(self.status(model) for model in models))
        return {"items": [
            {**model.model_dump(exclude={"url", "enabled"}, exclude_none=True), "status": status}
            for model, status in zip(models, statuses, strict=True)
        ]}

    async def ready(self):
        result = await self.listing()
        if not any(model["status"] in {"ready", "degraded"} for model in result["items"]):
            raise unavailable()

    def candidates(self, request):
        primary = self.select(request.model, "chat")
        result = [primary]
        if request.fallback.enabled:
            ids = request.fallback.models or [
                model.id for model in self.models.values() if model.kind == "chat" and model.id != primary.id
            ]
            for model_id in ids:
                model = self.select(model_id, "chat")
                if model not in result:
                    result.append(model)
        return result
