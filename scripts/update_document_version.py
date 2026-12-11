"""Загружает новую версию существующего документа (по заголовку или id).

Запуск: python scripts/update_document_version.py --title "Положение о работе с персоналом" \
          --file "F:\\...\\01 Положение о работе с персоналом.docx" --summary "Изменено ..."
"""

from __future__ import annotations

import argparse
import sys
import time
import uuid
from pathlib import Path

import httpx

BASE = "http://127.0.0.1:8080"
ORIGIN = "http://localhost:3000"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class App:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.client = httpx.Client(timeout=120.0)
        self.headers: dict = {}

    def login(self) -> None:
        response = self.client.post(
            f"{self.base}/v1/auth/login",
            json={"username": "admin", "password": "admin"},
            headers={"Origin": ORIGIN},
        )
        response.raise_for_status()
        cookie = "; ".join(value.split(";")[0] for value in response.headers.get_list("set-cookie"))
        self.headers = {"Origin": ORIGIN, "Cookie": cookie}

    def post(self, path: str, body: dict, idempotent: bool = True):
        extra = {"Idempotency-Key": str(uuid.uuid4())} if idempotent else {}
        return self.client.post(f"{self.base}{path}", headers={**self.headers, **extra}, json=body)

    def get(self, path: str, **params):
        return self.client.get(f"{self.base}{path}", headers=self.headers, params=params or None)


def find_document(app: App, title: str) -> dict:
    response = app.get("/v1/documents", q=title, limit=20)
    response.raise_for_status()
    items = response.json().get("items", [])
    for item in items:
        if item.get("title") == title:
            return item
    raise SystemExit(f"document not found: {title}; candidates: {[i.get('title') for i in items]}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default=BASE)
    parser.add_argument("--title", required=True)
    parser.add_argument("--file", required=True)
    parser.add_argument("--summary", default="Обновление документа")
    parser.add_argument("--timeout", type=float, default=300.0)
    args = parser.parse_args()

    path = Path(args.file)
    if not path.is_file():
        print(f"file not found: {path}")
        return 1
    content = path.read_bytes()
    mime = DOCX if path.suffix.lower() == ".docx" else "application/octet-stream"

    app = App(args.base)
    app.login()
    document = find_document(app, args.title)
    document_id = document["id"]
    print(f"document: {document_id} ({document.get('status')})")

    versions = app.get(f"/v1/documents/{document_id}/versions", limit=10).json().get("items", [])
    current = versions[-1] if versions else {}
    print(f"current version: {current.get('version_no')} sha={str(current.get('sha256'))[:12]}")

    ticket = app.post("/v1/uploads", {"file_name": path.name, "mime": mime, "size_bytes": len(content)})
    if ticket.status_code != 201:
        print(f"upload ticket failed: {ticket.status_code} {ticket.text[:200]}")
        return 1
    data = ticket.json()
    presigned = data["presigned_url"].replace("http://s3:9000", "http://127.0.0.1:9000")
    put = app.client.put(presigned, content=content,
                         headers={**data.get("headers", {}), "Content-Type": mime})
    if put.status_code not in (200, 201):
        print(f"PUT failed: {put.status_code} {put.text[:200]}")
        return 1

    created = app.post(f"/v1/documents/{document_id}/versions", {
        "upload_id": data["upload_id"], "change_summary": args.summary,
    })
    if created.status_code not in (200, 201, 202):
        print(f"create version failed: {created.status_code} {created.text[:300]}")
        return 1
    print("accepted:", created.json())

    deadline = time.time() + args.timeout
    status = "pending"
    body = {}
    while time.time() < deadline:
        detail = app.get(f"/v1/documents/{document_id}/status")
        if detail.status_code == 200:
            body = detail.json()
            status = body.get("status", "")
        if status in ("ready", "failed"):
            break
        time.sleep(4)

    versions = app.get(f"/v1/documents/{document_id}/versions", limit=10).json().get("items", [])
    latest = versions[-1] if versions else {}
    print(f"status={status} version={latest.get('version_no')} sha={str(latest.get('sha256'))[:12]}")
    print("status body:", body)
    return 0 if status == "ready" else 1


if __name__ == "__main__":
    sys.exit(main())
