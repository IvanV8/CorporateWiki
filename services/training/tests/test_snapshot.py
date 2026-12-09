import httpx
from alembic import command
from alembic.config import Config
from conftest import APPROVED_EXAMPLES, DATASET_ID, SERVICE
from sqlalchemy import select, text
from test_api import JOBS, assert_problem, key_headers, new_job, request_body

from app.db.models import Job


async def test_job_persists_approved_examples(api, sessions):
    client, datasets = api
    job = await new_job(client)
    datasets.responses[f"{DATASET_ID}/examples"] = httpx.Response(200, json={"items": []})

    async with sessions() as session:
        snapshot, count = (
            await session.execute(select(Job.examples, Job.examples_used).where(Job.id == job["id"]))
        ).one()
        assert snapshot == APPROVED_EXAMPLES
        assert count == len(APPROVED_EXAMPLES)
    assert "examples" not in job


async def test_job_rejects_empty_approved_page_even_when_dataset_count_is_positive(api):
    client, datasets = api
    datasets.responses[f"{DATASET_ID}/examples"] = httpx.Response(200, json={"items": []})

    response = await client.post(JOBS, json=request_body(), headers=key_headers())
    assert_problem(response, 422, "NO_APPROVED_EXAMPLES")
    assert (await client.get(JOBS)).json()["items"] == []


async def test_snapshot_migration_upgrades_legacy_jobs(sessions):
    config = Config(str(SERVICE / "alembic.ini"))

    def downgrade(connection):
        config.attributes["connection"] = connection
        command.downgrade(config, "training_0001")

    def upgrade(connection):
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
        command.upgrade(config, "head")

    async with sessions.begin() as session:
        connection = await session.connection()
        await connection.run_sync(downgrade)
        await session.execute(text("""
            INSERT INTO jobs (
                id, dataset_id, dataset_version, base_model, method, hyperparams, examples_used,
                status, progress, log, mock, created_by, created_at, trace_id
            ) VALUES (
                'legacy-job', 'approved', 7, 'model', 'qlora', '{}', 19,
                'succeeded', '{}', '[]', true, 'alice', now(), 'legacy-trace'
            )
        """))
        await connection.run_sync(upgrade)

        result = await session.execute(text("SELECT examples, pg_typeof(examples)::text FROM jobs"))
        assert result.one() == ([], "jsonb")
        await session.execute(text("UPDATE jobs SET examples_used = 0 WHERE id = 'legacy-job'"))
        assert (await session.get(Job, "legacy-job")).examples_used == 0
