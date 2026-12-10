"""Загружает демонстрационный DOCX и ждёт индексации реальными эмбеддингами.

Запуск: python scripts/upload_sample.py
"""

from __future__ import annotations

import io
import time
import uuid

import httpx
from docx import Document

BASE = "http://127.0.0.1:8080"

PARAGRAPHS = [
    ("Положение об отпусках (bge-m3)", 0),
    ("4. Отпуск без сохранения заработной платы", 1),
    (
        "Работнику может быть предоставлен отпуск без сохранения заработной платы по семейным "
        "обстоятельствам и другим уважительным причинам на срок до 14 календарных дней.",
        0,
    ),
    (
        "Отпуск предоставляется по письменному заявлению работника и оформляется приказом "
        "руководителя подразделения.",
        0,
    ),
    ("5. Командировки", 1),
    (
        "Заявку на командировку подают не позднее чем за пять рабочих дней до начала поездки. "
        "Суточные при однодневной командировке не выплачиваются.",
        0,
    ),
]


def build_docx() -> bytes:
    document = Document()
    for text, level in PARAGRAPHS:
        if level == 0:
            document.add_heading(text, level=1)
        elif level == 1:
            document.add_heading(text, level=2)
        else:
            document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def main() -> int:
    client = httpx.Client(timeout=60.0)
    login = client.post(
        f"{BASE}/v1/auth/login",
        json={"username": "admin", "password": "admin"},
        headers={"Origin": "http://localhost:3000"},
    )
    cookie = "; ".join(value.split(";")[0] for value in login.headers.get_list("set-cookie"))
    headers = {"Origin": "http://localhost:3000", "Cookie": cookie}
    content = build_docx()
    mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

    ticket = client.post(
        f"{BASE}/v1/uploads",
        json={"file_name": "otpuska-bge-m3.docx", "mime": mime, "size_bytes": len(content)},
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
    )
    ticket.raise_for_status()
    upload = ticket.json()
    # Presigned URL is generated inside the compose network (s3:9000); host must use localhost.
    presigned = upload["presigned_url"].replace("http://s3:9000", "http://127.0.0.1:9000")
    put = client.put(
        presigned,
        content=content,
        headers={**upload.get("headers", {}), "Content-Type": mime},
    )
    put.raise_for_status()

    created = client.post(
        f"{BASE}/v1/documents",
        json={
            "upload_id": upload["upload_id"],
            "space_id": "hr",
            "title": "Положение об отпусках (bge-m3)",
            "doc_type": "policy",
        },
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
    )
    created.raise_for_status()
    document_id = created.json()["document_id"]
    print("document", document_id)

    status = ""
    for _ in range(60):
        time.sleep(2)
        body = client.get(f"{BASE}/v1/documents/{document_id}/status", headers=headers).json()
        status = body.get("status", "")
        if status in {"ready", "failed"}:
            break
    print("status", status)
    return 0 if status == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())
