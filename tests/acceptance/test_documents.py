"""Приёмка documents: загрузка, версии, контент, ACL, мягкое удаление.

Критерии — docs/briefs/02-documents.md. Загрузка идёт реальным путём:
presigned URL → S3 (MinIO) → создание документа.
"""

import uuid

import httpx
import pytest

from conftest import mint_act_token

pytestmark = pytest.mark.documents

PDF_MIME = "application/pdf"


def _pdf_bytes(tag: str) -> bytes:
    return b"%PDF-1.4\n% acceptance test " + tag.encode() + b"\n%%EOF\n"


def _upload_and_create(
    admin,
    *,
    space_id: str,
    title: str,
    content: bytes | None = None,
    mime: str = PDF_MIME,
) -> tuple[str, str]:
    payload = content or _pdf_bytes(uuid.uuid4().hex)
    ticket = admin.post(
        "/v1/uploads",
        json={"file_name": "doc.pdf", "mime": mime, "size_bytes": len(payload)},
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert ticket.status_code == 201, ticket.text
    data = ticket.json()

    put = httpx.put(data["presigned_url"], content=payload, headers={**data.get("headers", {}), "Content-Type": mime}, timeout=20.0)
    assert put.status_code in (200, 204), f"S3 отверг загрузку: {put.status_code} {put.text}"

    created = admin.post(
        "/v1/documents",
        json={
            "upload_id": data["upload_id"],
            "space_id": space_id,
            "title": title,
            "doc_type": "policy",
        },
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert created.status_code == 202, created.text
    body = created.json()
    return body["document_id"], body["version_id"]


def test_upload_and_create(admin) -> None:
    document_id, _ = _upload_and_create(admin, space_id="hr", title="Положение об отпусках")

    fetched = admin.get(f"/v1/documents/{document_id}")
    assert fetched.status_code == 200, fetched.text
    body = fetched.json()
    assert body["status"] in {"pending", "parsing", "chunking", "embedding", "ready"}
    assert body["current_version"] == 1
    assert body["space_id"] == "hr"


def test_duplicate_content(admin) -> None:
    content = _pdf_bytes(f"dup-{uuid.uuid4().hex}")
    first_id, _ = _upload_and_create(
        admin, space_id="hr", title=f"Дубль A {uuid.uuid4().hex[:6]}", content=content
    )

    ticket = admin.post(
        "/v1/uploads",
        json={"file_name": "doc.pdf", "mime": PDF_MIME, "size_bytes": len(content)},
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert ticket.status_code == 201
    data = ticket.json()
    assert httpx.put(data["presigned_url"], content=content, headers={**data.get("headers", {}), "Content-Type": PDF_MIME}, timeout=20.0).status_code in (200, 204)

    second = admin.post(
        "/v1/documents",
        json={
            "upload_id": data["upload_id"],
            "space_id": "hr",
            "title": f"Дубль B {uuid.uuid4().hex[:6]}",
            "doc_type": "policy",
        },
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert second.status_code == 409, second.text
    problem = second.json()
    assert problem["code"] == "DUPLICATE_CONTENT"
    assert problem.get("existing_document_id") == first_id or first_id in second.text


def test_content_with_anchors(admin) -> None:
    document_id, _ = _upload_and_create(admin, space_id="hr", title=f"Контент {uuid.uuid4().hex[:6]}")

    anchor = "#chunk-abc12345"
    # Якорь обязан присутствовать в разметке: documents проверяет id-атрибуты.
    markdown = f"# Положение\n\n<a id=\"{anchor[1:]}\"></a>\n\n## 4. Отпуск\n\nТекст про отпуск."
    act = mint_act_token(subject="ingest", roles=(), spaces=("hr",), actor_type="service")
    pushed = admin.put(
        f"/internal/v1/documents/{document_id}/versions/1/content",
        headers={"X-Act-Token": act} if act else {},
        json={
            "markdown": markdown,
            "toc": [{"title": "4. Отпуск", "level": 2, "anchor": anchor}],
            "chunk_anchors": [
                {
                    "chunk_id": "abc12345",
                    "heading_path": "Положение > 4. Отпуск",
                    "anchor": anchor,
                    "page_from": 1,
                    "page_to": 1,
                    "char_start": 0,
                    "char_end": len(markdown),
                }
            ],
            "page_count": 1,
        },
    )
    assert pushed.status_code in (200, 202, 204), pushed.text

    content = admin.get(f"/v1/documents/{document_id}/content")
    assert content.status_code == 200, content.text
    body = content.json()
    assert body["markdown"].startswith("# Положение")
    assert body["toc"][0]["anchor"] == anchor
    assert body["chunks"][0]["anchor"] == anchor
    assert body["etag"]


def test_batch_resolve_acl(admin, viewer) -> None:
    document_id, _ = _upload_and_create(
        admin, space_id="finance", title=f"Бюджет {uuid.uuid4().hex[:6]}"
    )

    response = viewer.post("/v1/documents:batchResolve", json={"document_ids": [document_id]})
    assert response.status_code == 200, response.text
    item = response.json()["items"][0]
    assert item["document_id"] == document_id
    assert item["accessible"] is False
    assert "title" not in item or item.get("title") in (None, "")


def test_limit_validation(admin) -> None:
    assert admin.get("/v1/documents", params={"limit": 1000}).status_code == 422
    assert admin.get("/v1/documents", params={"limit": 0}).status_code == 422


def test_soft_delete(admin) -> None:
    document_id, _ = _upload_and_create(
        admin, space_id="hr", title=f"Удаляемый {uuid.uuid4().hex[:6]}"
    )
    deleted = admin.delete(f"/v1/documents/{document_id}")
    assert deleted.status_code == 202, deleted.text

    assert admin.get(f"/v1/documents/{document_id}").status_code == 410

    listed = admin.get("/v1/documents", params={"limit": 100})
    assert document_id not in {item["id"] for item in listed.json()["items"]}


def test_patch_requires_if_match(admin) -> None:
    document_id, _ = _upload_and_create(
        admin, space_id="hr", title=f"Патч {uuid.uuid4().hex[:6]}"
    )

    without = admin.patch(f"/v1/documents/{document_id}", json={"title": "Новое имя"})
    assert without.status_code == 422, without.text

    stale = admin.patch(
        f"/v1/documents/{document_id}",
        json={"title": "Новое имя"},
        headers={"If-Match": '"stale-etag"'},
    )
    assert stale.status_code == 412, stale.text


def test_internal_content_accepts_dev_service(admin) -> None:
    """ingest передаёт контент по X-Dev-Service: ingest (только при AUTH_DEV_MODE)."""
    document_id, _ = _upload_and_create(
        admin, space_id="hr", title=f"Для ingest {uuid.uuid4().hex[:6]}"
    )
    anchor = "#chunk-svc12345"
    response = admin.put(
        f"/internal/v1/documents/{document_id}/versions/1/content",
        json={
            "markdown": f'# Документ\n\n<a id="{anchor[1:]}"></a>\n\nТекст.',
            "toc": [{"title": "Документ", "level": 1, "anchor": anchor}],
            "chunk_anchors": [
                {
                    "chunk_id": "svc12345",
                    "heading_path": "Документ",
                    "anchor": anchor,
                    "page_from": 1,
                    "page_to": 1,
                    "char_start": 0,
                    "char_end": 10,
                }
            ],
            "page_count": 1,
        },
        headers={"X-Dev-Service": "ingest"},
    )
    assert response.status_code in (200, 202, 204), response.text