import hashlib
import json
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.evaluation import EvaluationRun
from app.db import repository
from app.db.models import Deployment, IdempotencyRecord, ModelVersion, now
from app.domain.errors import Problem
from app.events.envelope import DEPLOYED, REGISTERED, ROLLED_BACK, enqueue_event

EvaluationLookup = Callable[[str], Awaitable[EvaluationRun | None]]


def _request_hash(values: dict) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def _registered_response(model: ModelVersion) -> dict:
    return {
        "id": model.id,
        "alias": model.alias,
        "kind": model.kind,
        "base_model": model.base_model,
        "version": int(model.version),
        "status": model.status,
        "artifact_uri": model.artifact_uri,
        "dataset_id": model.dataset_id,
        "evaluation_id": model.evaluation_id,
        "metrics": model.metrics,
        "created_by": model.created_by,
        "created_at": model.created_at.isoformat(),
    }


def _active_response(model: ModelVersion, deployment: Deployment) -> dict:
    return {
        "alias": model.alias,
        "model_version_id": model.id,
        "version": int(model.version),
        "base_model": model.base_model,
        "kind": model.kind,
        "evaluation_id": model.evaluation_id,
        "metrics": model.metrics,
        "deployed_at": deployment.created_at.isoformat(),
        "deployed_by": deployment.actor,
    }


class RegistryService:
    def __init__(self, db: AsyncSession, *, traceparent: str | None = None) -> None:
        self.db = db
        self.traceparent = traceparent

    async def get_model(self, model_version_id: str) -> ModelVersion:
        model = await repository.find_model(self.db, model_version_id)
        if model is None:
            raise Problem(404, "MODEL_NOT_FOUND")
        return model

    async def list_models(
        self, *, kind: str | None, status: str | None, limit: int, cursor: str | None
    ) -> dict:
        items, next_cursor = await repository.list_models(self.db, kind, status, limit, cursor)
        return {"items": items, "next_cursor": next_cursor}

    async def list_deployments(self, *, alias: str | None, limit: int, cursor: str | None) -> dict:
        items, next_cursor = await repository.list_deployments(self.db, alias, limit, cursor)
        return {"items": items, "next_cursor": next_cursor}

    async def list_active(self) -> dict:
        rows = await repository.list_active(self.db)
        return {"items": [_active_response(model, deployment) for model, deployment in rows]}

    async def register(
        self,
        *,
        alias: str,
        kind: str,
        base_model: str,
        version: int,
        actor: str,
        idempotency_key: UUID,
        fetch_evaluation: EvaluationLookup,
        artifact_uri: str | None = None,
        dataset_id: str | None = None,
        evaluation_id: str | None = None,
        metrics: dict[str, float | None] | None = None,
    ) -> dict:
        values = {
            "alias": alias,
            "kind": kind,
            "base_model": base_model,
            "version": version,
            "artifact_uri": artifact_uri,
            "dataset_id": dataset_id,
            "evaluation_id": evaluation_id,
            "metrics": metrics,
        }
        digest = _request_hash(values)
        async with self.db.begin():
            saved = await repository.idempotency_replay(self.db, "register", actor, idempotency_key, digest)
            if saved is not None:
                return saved
            if await repository.has_version(self.db, alias, version):
                raise Problem(409, "VERSION_EXISTS")

            status = "registered"
            if kind == "adapter":
                if not evaluation_id:
                    raise Problem(422, "EVALUATION_REQUIRED")
                evaluation = await fetch_evaluation(evaluation_id)
                if evaluation is None:
                    raise Problem(422, "EVALUATION_NOT_FOUND")
                if evaluation.status != "succeeded":
                    raise Problem(422, "EVALUATION_NOT_COMPLETED")
                if metrics is None:
                    metrics = evaluation.metrics.model_dump(exclude_none=True)
                status = "evaluated"

            values["metrics"] = metrics if metrics is not None else {}
            model = await repository.create_model(self.db, **values, status=status, created_by=actor)
            enqueue_event(self.db, model, REGISTERED, traceparent=self.traceparent)
            response = _registered_response(model)
            self._remember("register", actor, idempotency_key, digest, response)
            return response

    async def deploy(self, *, model_version_id: str, actor: str, note: str | None = None) -> dict:
        async with self.db.begin():
            model = await repository.find_model_for_update(self.db, model_version_id)
            if model.status == "deployed":
                raise Problem(409, "ALREADY_ACTIVE")
            if model.status not in {"registered", "evaluated"}:
                raise Problem(409, "MODEL_NOT_DEPLOYABLE")
            previous = await repository.active_for_alias(self.db, model.alias)
            return await self._activate(model, previous, actor=actor, action="deploy", note=note)

    async def rollback(
        self, *, alias: str, actor: str, idempotency_key: UUID, to_version_id: str | None = None
    ) -> dict:
        digest = _request_hash({"alias": alias, "to_version_id": to_version_id})
        async with self.db.begin():
            saved = await repository.idempotency_replay(self.db, "rollback", actor, idempotency_key, digest)
            if saved is not None:
                return saved
            await repository.lock_alias(self.db, alias)
            previous = await repository.active_for_alias(self.db, alias)
            if previous is None:
                raise Problem(409, "NO_PREVIOUS_DEPLOYMENT")

            target_id = to_version_id
            if target_id is None:
                latest = await repository.latest_deployment(self.db, alias)
                target_id = latest.previous_version_id if latest is not None else None
            target = await repository.find_model(self.db, target_id) if target_id is not None else None
            if target is None or target.alias != alias or target.status == "retired":
                raise Problem(409, "NO_PREVIOUS_DEPLOYMENT")
            if target.id == previous.id:
                raise Problem(409, "ALREADY_ACTIVE")

            response = await self._activate(target, previous, actor=actor, action="rollback")
            self._remember("rollback", actor, idempotency_key, digest, response)
            return response

    async def retire(self, model_version_id: str) -> ModelVersion:
        async with self.db.begin():
            model = await repository.find_model_for_update(self.db, model_version_id)
            if model.status == "deployed":
                raise Problem(409, "ACTIVE_DEPLOYMENT")
            if model.status != "retired":
                model.status = "retired"
                model.retired_at = now()
            return model

    def _remember(self, operation: str, actor: str, key: UUID, digest: str, response: dict) -> None:
        self.db.add(
            IdempotencyRecord(
                operation=operation,
                owner_id=actor,
                key=str(key),
                request_hash=digest,
                response=response,
            )
        )

    async def _activate(
        self,
        model: ModelVersion,
        previous: ModelVersion | None,
        *,
        actor: str,
        action: Literal["deploy", "rollback"],
        note: str | None = None,
    ) -> dict:
        deployed_at = now()
        if previous is not None:
            if previous.deployed_at is not None and deployed_at <= previous.deployed_at:
                deployed_at = previous.deployed_at + timedelta(microseconds=1)
            previous.status = "evaluated"
            # Release the unique active-alias slot before setting the new version's status.
            await self.db.flush()

        model.status = "deployed"
        model.deployed_at = deployed_at
        deployment = Deployment(
            alias=model.alias,
            model_version_id=model.id,
            previous_version_id=previous.id if previous is not None else None,
            action=action,
            actor=actor,
            note=note,
            created_at=deployed_at,
        )
        self.db.add(deployment)
        await self.db.flush()
        enqueue_event(
            self.db,
            model,
            DEPLOYED if action == "deploy" else ROLLED_BACK,
            deployment=deployment,
            traceparent=self.traceparent,
        )
        return _active_response(model, deployment)
