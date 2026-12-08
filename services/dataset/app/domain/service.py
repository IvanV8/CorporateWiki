from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Dataset, Example, now
from app.db.repository import existing_pairs
from app.domain.errors import DatasetError
from app.events.producer import record_review_event

REVIEW_STATUSES = {"approved", "rejected"}
TRANSITIONS = {"draft": {"pending"}, "pending": REVIEW_STATUSES}


def touch_dataset(dataset: Dataset) -> None:
    dataset.version += 1
    dataset.updated_at = now()


async def refresh_counts(db: AsyncSession, dataset: Dataset) -> None:
    await db.flush()
    counts = await db.execute(
        select(
            func.count(),
            func.count().filter(Example.status == "pending"),
            func.count().filter(Example.status == "approved"),
        ).where(Example.dataset_id == dataset.id)
    )
    dataset.examples_total, dataset.examples_pending, dataset.examples_approved = counts.one()
    touch_dataset(dataset)


async def create_dataset(db: AsyncSession, actor: str, space: str | None, fields: dict) -> Dataset:
    dataset = Dataset(created_by=actor, space_id=space, **fields)
    db.add(dataset)
    await db.flush()
    return dataset


def update_dataset(dataset: Dataset, fields: dict) -> Dataset:
    if apply_changes(dataset, fields):
        touch_dataset(dataset)
    return dataset


async def delete_dataset(db: AsyncSession, dataset: Dataset) -> None:
    if dataset.status == "ready" or dataset.examples_approved:
        raise DatasetError(
            409, "INVALID_TRANSITION", "A ready dataset or one with approved examples is retained"
        )
    await db.delete(dataset)


async def create_example(db: AsyncSession, dataset: Dataset, actor: str, fields: dict) -> Example:
    example = Example(dataset_id=dataset.id, author=actor, **fields)
    db.add(example)
    await refresh_counts(db, dataset)
    return example


def apply_changes(record: Dataset | Example, fields: dict) -> bool:
    changed = False
    for field, value in fields.items():
        if getattr(record, field) != value:
            setattr(record, field, value)
            changed = True
    return changed


async def update_example(
    db: AsyncSession,
    dataset: Dataset,
    example: Example,
    actor: str,
    admin: bool,
    fields: dict,
    trace_id: str,
) -> Example:
    changes = fields.copy()
    next_status = changes.pop("status", None)
    reviewed = next_status in REVIEW_STATUSES
    if reviewed and not admin:
        raise DatasetError(403, "ADMIN_REQUIRED", "Only administrators can review examples")
    if next_status is not None and next_status not in TRANSITIONS.get(example.status, ()):
        raise DatasetError(409, "INVALID_TRANSITION", f"Cannot move from {example.status} to {next_status}")
    if changes and example.status != "draft":
        raise DatasetError(409, "INVALID_TRANSITION", "Only draft examples can be edited")

    if next_status is not None:
        changes["status"] = next_status
    if not apply_changes(example, changes):
        return example
    example.updated_at = now()
    if reviewed:
        example.reviewed_by = actor
        example.reviewed_at = example.updated_at
        record_review_event(db, example, trace_id)
    await refresh_counts(db, dataset)
    return example


async def delete_example(db: AsyncSession, dataset: Dataset, example: Example) -> None:
    if example.status != "draft":
        raise DatasetError(409, "INVALID_TRANSITION", "Only draft examples can be deleted")
    await db.delete(example)
    await refresh_counts(db, dataset)


async def import_examples(db: AsyncSession, dataset: Dataset, actor: str, records: list[dict]) -> int:
    candidates = {(row["question"], row["reference_answer"]): row for row in reversed(records)}
    stored = await existing_pairs(db, dataset.id, list(candidates))
    examples = [
        {"dataset_id": dataset.id, "author": actor, **fields}
        for pair, fields in candidates.items()
        if pair not in stored
    ]
    if examples:
        await db.execute(insert(Example), examples, execution_options={"render_nulls": True})
        await refresh_counts(db, dataset)
    return len(examples)
