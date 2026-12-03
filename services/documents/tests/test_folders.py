import time

import jwt
import pytest
from conftest import (
    ADMIN,
    CONTRACT,
    OUTSIDER,
    READER,
    ROOT,
    assert_problem,
    assert_schema,
    completed,
    document,
    key,
    upload,
)
from sqlalchemy import func, select, text

from app.db.models import Document, Folder, Outbox


async def folder(api, **changes):
    response = await api[0].post(
        "/v1/folders", headers=key(), json={"space_id": "hr", "name": "Policies", **changes}
    )
    assert response.status_code == 201, response.text
    assert_schema(response, "Folder")
    return response.json()


async def test_folder_lifecycle_tree_and_outbox(api):
    client, _, sessions, _ = api
    root = await folder(api)
    child = await folder(api, parent_id=root["id"], name="Child")
    response = await client.get("/v1/folders", headers=READER, params={"space_id": "hr"})
    assert_schema(response, "FolderList")
    assert {item["id"] for item in response.json()["items"]} == {root["id"], child["id"]}
    children = await client.get(
        "/v1/folders", headers=READER, params={"space_id": "hr", "parent_id": root["id"]}
    )
    assert [item["id"] for item in children.json()["items"]] == [child["id"]]
    assert_problem(await client.delete(f"/v1/folders/{root['id']}", headers=ADMIN), 409, "FOLDER_NOT_EMPTY")
    moved = await client.patch(
        f"/v1/folders/{child['id']}", headers=ADMIN, json={"name": "Moved", "parent_id": None}
    )
    assert moved.status_code == 200
    assert_schema(moved, "Folder")
    assert moved.json()["parent_id"] is None
    assert moved.json()["name"] == "Moved"
    for item in (root, child):
        assert (await client.delete(f"/v1/folders/{item['id']}", headers=ADMIN)).status_code == 204
    async with sessions() as session:
        events = list(await session.scalars(select(Outbox)))
        assert [row.event["type"] for row in events].count("documents.folder.created.v1") == 2
        assert [row.event["type"] for row in events].count("documents.folder.deleted.v1") == 2
        assert all(row.event["specversion"] == "1.0" for row in events)
        assert await session.scalar(select(func.count()).select_from(Folder)) == 0


async def test_folder_duplicates_cycles_and_idempotency(api):
    client = api[0]
    headers = key()
    body = {"space_id": "hr", "name": "Root"}
    first = await client.post("/v1/folders", headers=headers, json=body)
    replay = await client.post("/v1/folders", headers=headers, json=body)
    assert first.status_code == replay.status_code == 201
    assert first.json() == replay.json()
    root = first.json()
    assert_problem(await client.post("/v1/folders", headers=key(), json=body), 409, "FOLDER_EXISTS")
    assert_problem(
        await client.post("/v1/folders", headers=headers, json={**body, "name": "Other"}),
        409,
        "IDEMPOTENCY_CONFLICT",
    )
    child = await folder(api, name="Child", parent_id=root["id"])
    await folder(api, name="Child")  # Equal names under different parents are valid.
    assert_problem(
        await client.patch(f"/v1/folders/{child['id']}", headers=ADMIN, json={"parent_id": None}),
        409,
        "FOLDER_EXISTS",
    )
    for parent in (root["id"], child["id"]):
        assert_problem(
            await client.patch(f"/v1/folders/{root['id']}", headers=ADMIN, json={"parent_id": parent}),
            409,
            "FOLDER_CYCLE",
        )
    assert_problem(
        await client.patch(
            f"/v1/folders/{child['id']}", headers=ADMIN, json={"name": "Root", "parent_id": None}
        ),
        409,
        "FOLDER_EXISTS",
    )


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("get", "/v1/folders?space_id=hr", None),
        ("post", "/v1/folders", {"space_id": "hr", "name": "A"}),
        ("patch", "/v1/folders/missing", {"name": "A"}),
        ("delete", "/v1/folders/missing", None),
    ],
)
async def test_folder_authentication(api, method, path, body):
    assert_problem(await api[0].request(method, path, json=body), 401)
    api[3].state.settings.auth_dev_mode = False
    assert_problem(await api[0].request(method, path, headers=ADMIN, json=body), 401)


async def test_folder_acl_and_missing_resources(api):
    client = api[0]
    private = await folder(api, space_id="finance")
    public = await folder(api)
    assert_problem(await client.get("/v1/folders?space_id=finance", headers=READER), 403)
    assert_problem(await client.get("/v1/folders?space_id=hr", headers=OUTSIDER), 403)
    assert_problem(
        await client.post("/v1/folders", headers=key(), json={"space_id": "other", "name": "A"}), 403
    )
    for method, body in (
        ("post", {"space_id": "hr", "name": "A"}),
        ("patch", {"name": "A"}),
        ("delete", None),
    ):
        path = "/v1/folders" if method == "post" else f"/v1/folders/{public['id']}"
        assert_problem(await client.request(method, path, headers=key(READER), json=body), 403)
    restricted_admin = {"X-Dev-User": "admin:admin:hr"}
    for target in (private["id"], "missing"):
        for method, body in (("patch", {"name": "A"}), ("delete", None)):
            assert_problem(
                await client.request(method, f"/v1/folders/{target}", headers=restricted_admin, json=body),
                404,
                "FOLDER_NOT_FOUND",
            )
    for parent in (private["id"], "missing"):
        assert_problem(
            await client.post(
                "/v1/folders", headers=key(), json={"space_id": "hr", "name": "A", "parent_id": parent}
            ),
            404,
        )
        assert_problem(
            await client.patch(f"/v1/folders/{public['id']}", headers=ADMIN, json={"parent_id": parent}), 404
        )
        assert_problem(
            await client.get("/v1/folders", headers=READER, params={"space_id": "hr", "parent_id": parent}),
            404,
        )
    items = (await client.get("/v1/folders?space_id=hr", headers=READER)).json()["items"]
    assert [item["id"] for item in items] == [public["id"]]


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("get", "/v1/folders", None),
        ("post", "/v1/folders", {"space_id": "hr", "name": ""}),
        ("post", "/v1/folders", {"space_id": "hr", "name": "x" * 101}),
        ("post", "/v1/folders", {"space_id": "hr", "name": "A", "parent_id": None}),
        ("patch", "/v1/folders/missing", {}),
        ("patch", "/v1/folders/missing", {"name": None}),
    ],
)
async def test_folder_validation(api, method, path, body):
    assert_problem(await api[0].request(method, path, headers=key(), json=body), 422)


async def test_document_metadata_filters_counts_and_folder_delete(api, signing_key):
    client = api[0]
    root = await folder(api)
    other = await folder(api, name="Other")
    item = await document(api, department="HR", folder_id=root["id"])
    path = f"/v1/documents/{item['document_id']}"
    current = await client.get(path, headers=ADMIN)
    assert_schema(current, "Document")
    assert current.json()["owner"] == {"id": "admin", "display_name": "admin"}
    assert current.json()["department"] == "HR"
    assert current.json()["folder_id"] == root["id"]
    assert current.json()["current_version"] == 1
    for department, folder_id, expected in (
        ("HR", root["id"], 1),
        ("IT", root["id"], 0),
        ("HR", other["id"], 0),
    ):
        result = await client.get(
            "/v1/documents", headers=ADMIN, params={"department": department, "folder_id": folder_id}
        )
        assert len(result.json()["items"]) == expected
    # Pending documents and document ACL must not leak through the count.
    counts = (await client.get("/v1/folders?space_id=hr", headers=READER)).json()["items"]
    assert all(row["document_count"] == 0 for row in counts)
    await completed(api, item, signing_key)
    counts = (await client.get("/v1/folders?space_id=hr", headers=READER)).json()["items"]
    assert next(row for row in counts if row["id"] == root["id"])["document_count"] == 1
    assert_problem(await client.delete(f"/v1/folders/{root['id']}", headers=ADMIN), 409, "FOLDER_NOT_EMPTY")
    current = await client.get(path, headers=ADMIN)
    moved = await client.patch(
        path,
        headers={**ADMIN, "If-Match": current.headers["etag"]},
        json={"folder_id": other["id"], "department": "IT", "acl": ["private"]},
    )
    assert moved.status_code == 200
    assert moved.json()["folder_id"] == other["id"]
    assert moved.json()["department"] == "IT"
    assert moved.json()["owner"] == current.json()["owner"]
    counts = (await client.get("/v1/folders?space_id=hr", headers=READER)).json()["items"]
    assert all(row["document_count"] == 0 for row in counts)
    cleared = await client.patch(
        path, headers={**ADMIN, "If-Match": moved.headers["etag"]}, json={"folder_id": None}
    )
    assert cleared.status_code == 200
    assert cleared.json()["folder_id"] is None
    assert_schema(cleared, "Document")
    assert (await client.delete(f"/v1/folders/{other['id']}", headers=ADMIN)).status_code == 204


async def test_document_folder_space_isolation(api):
    client = api[0]
    private = await folder(api, space_id="finance")
    root = await folder(api)
    upload_id = await upload(api)
    assert_problem(
        await client.post(
            "/v1/documents",
            headers=key(),
            json={
                "upload_id": upload_id,
                "space_id": "hr",
                "title": "A",
                "doc_type": "other",
                "folder_id": private["id"],
            },
        ),
        404,
        "FOLDER_NOT_FOUND",
    )
    item = await document(api, folder_id=root["id"])
    path = f"/v1/documents/{item['document_id']}"
    current = await client.get(path, headers=ADMIN)
    assert_problem(
        await client.patch(
            path, headers={**ADMIN, "If-Match": current.headers["etag"]}, json={"folder_id": private["id"]}
        ),
        404,
    )
    assert_problem(
        await client.patch(
            path,
            headers={**ADMIN, "If-Match": current.headers["etag"]},
            json={"space_id": "finance", "folder_id": root["id"]},
        ),
        404,
    )
    moved = await client.patch(
        path, headers={**ADMIN, "If-Match": current.headers["etag"]}, json={"space_id": "finance"}
    )
    assert moved.status_code == 200
    assert moved.json()["folder_id"] is None
    assert_problem(await client.get(path, headers=READER), 404)
    assert (await client.get("/v1/documents", headers=READER, params={"folder_id": root["id"]})).json()[
        "items"
    ] == []


async def test_owner_signed_name_and_legacy_null(api, signing_key):
    client = api[0]
    upload_id = await upload(api)
    claims = {
        "sub": "admin",
        "name": "Alice Example",
        "roles": ["admin"],
        "spaces": ["hr"],
        "iss": "access",
        "aud": "documents",
        "iat": int(time.time()),
        "exp": int(time.time()) + 60,
    }
    token = jwt.encode(claims, signing_key[0], algorithm="EdDSA", headers={"kid": "test"})
    created = await client.post(
        "/v1/documents",
        headers={"X-Act-Token": token, "Idempotency-Key": key()["Idempotency-Key"]},
        json={
            "upload_id": upload_id,
            "space_id": "hr",
            "title": "A",
            "doc_type": "other",
        },
    )
    assert created.status_code == 202
    path = f"/v1/documents/{created.json()['document_id']}"
    assert (await client.get(path, headers=ADMIN)).json()["owner"] == {
        "id": "admin",
        "display_name": "Alice Example",
    }
    async with api[2]() as session, session.begin():
        row = await session.get(Document, created.json()["document_id"])
        row.owner = None
    legacy = await client.get(path, headers=ADMIN)
    assert legacy.json()["owner"] is None
    assert_schema(legacy, "Document")


async def test_soft_deleted_documents_detach_on_folder_deletion(api):
    root = await folder(api)
    item = await document(api, folder_id=root["id"])
    assert (await api[0].delete(f"/v1/documents/{item['document_id']}", headers=ADMIN)).status_code == 202
    assert (await api[0].delete(f"/v1/folders/{root['id']}", headers=ADMIN)).status_code == 204
    async with api[2]() as session:
        assert (await session.get(Document, item["document_id"])).folder_id is None


async def test_migration_rollback_reupgrade_and_null_root_uniqueness(sessions):
    # The fixture has already upgraded an empty isolated schema twice.
    from alembic import command
    from alembic.config import Config
    from sqlalchemy.exc import IntegrityError

    def migrate(connection):
        import runpy

        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        config = Config(str(ROOT / "services/documents/alembic.ini"))
        config.attributes["connection"] = connection
        command.downgrade(config, "documents_0001")
        command.upgrade(config, "head")
        command.upgrade(config, "head")
        migration = runpy.run_path(str(ROOT / "services/documents/migrations/versions/0002_folders.py"))
        with Operations.context(MigrationContext.configure(connection)):
            migration["upgrade"]()
            migration["upgrade"]()

    async with sessions.kw["bind"].begin() as connection:
        await connection.run_sync(migrate)
        await connection.execute(text("INSERT INTO spaces(id, slug, title) VALUES ('hr', 'hr', 'HR')"))
        statement = text("""INSERT INTO folders(id, space_id, name, created_at, updated_at)
            VALUES (:id, 'hr', 'Root', now(), now())""")
        await connection.execute(statement, {"id": "first"})
        with pytest.raises(IntegrityError):
            async with connection.begin_nested():
                await connection.execute(statement, {"id": "duplicate"})


def test_all_contract_operation_ids_are_implemented():
    from app.main import app

    expected = {
        operation["operationId"]
        for path in CONTRACT["paths"].values()
        for operation in path.values()
        if isinstance(operation, dict) and "operationId" in operation
    }
    actual = {getattr(route, "operation_id", None) for route in app.routes}
    assert expected <= actual
