"""Перестройка тестовой базы знаний: удаление старых документов и загрузка новых по отделам.

Источник: F:\\Corporate wiki\\Тестовая база знаний — Контур Поля
Отделы (пространства) определяются по смыслу документа.

Запуск: python scripts/rebuild_knowledge_base.py [--source PATH] [--dry-run]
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
DEFAULT_SOURCE = Path(r"F:\Corporate wiki\Тестовая база знаний — Контур Поля")

# Отдел по смыслу документа: (slug, title, acl_policy)
DEPARTMENTS = {
    "hr": "Отдел персонала",
    "security": "Информационная безопасность",
    "projects": "Проектный отдел",
    "office": "Административный отдел",
    "clients": "Клиентский сервис",
}

# Файл -> (отдел, тип документа, заголовок)
DOCUMENTS = {
    "01 Положение о работе с персоналом.docx": ("hr", "policy", "Положение о работе с персоналом"),
    "02 Положение об информационной безопасности.docx": (
        "security", "policy", "Положение об информационной безопасности"),
    "03 Положение о коммерческой тайне.docx": ("security", "policy", "Положение о коммерческой тайне"),
    "04 Регламент работы над проектом.docx": ("projects", "regulation", "Регламент работы над проектом"),
    "05 Положение о хранении документации.docx": (
        "office", "policy", "Положение о хранении документации"),
    "06 Регламент взаимодействия с клиентами.docx": (
        "clients", "regulation", "Регламент взаимодействия с клиентами"),
    "07 График работы архитекторов.docx": ("projects", "other", "График работы архитекторов"),
    "08 График работы водителей.docx": ("office", "other", "График работы водителей"),
    "09 Лицензии для работы в Archicad.docx": (
        "projects", "instruction", "Лицензии для работы в Archicad"),
}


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

    def post(self, path: str, body: dict, idempotent: bool = True, **params):
        extra = {"Idempotency-Key": str(uuid.uuid4())} if idempotent else {}
        return self.client.post(f"{self.base}{path}", headers={**self.headers, **extra},
                                json=body, params=params or None)

    def get(self, path: str, **params):
        return self.client.get(f"{self.base}{path}", headers=self.headers, params=params or None)

    def delete(self, path: str):
        return self.client.delete(f"{self.base}{path}", headers=self.headers)


ACCESS = "http://127.0.0.1:8081"
DEV_HEADERS = {"X-Dev-User": "admin:admin:hr"}


def ensure_spaces(app: App) -> list[str]:
    spaces = app.get("/v1/spaces").json().get("items", [])
    existing = {item["id"] for item in spaces}
    print(f"spaces before: {sorted(existing)}")
    for slug, title in DEPARTMENTS.items():
        if slug in existing:
            continue
        # Gateway does not expose POST /v1/spaces; access accepts dev header in dev mode.
        response = app.client.post(
            f"{ACCESS}/v1/spaces",
            json={"slug": slug, "title": title, "acl_policy": "space_members"},
            headers=DEV_HEADERS,
        )
        status = "ok" if response.status_code == 201 else f"failed {response.status_code}: {response.text[:160]}"
        print(f"  create space {slug}: {status}")
        if response.status_code != 201:
            raise SystemExit(1)
    spaces = app.get("/v1/spaces").json().get("items", [])
    print("spaces after:", [(item["id"], item.get("title"), item.get("doc_count")) for item in spaces])
    return [item["id"] for item in spaces]


def delete_documents(app: App, document_ids: list[str]) -> None:
    print(f"deleting {len(document_ids)} documents...")
    for index, document_id in enumerate(document_ids, 1):
        response = app.delete(f"/v1/documents/{document_id}")
        if response.status_code not in (200, 202, 204):
            print(f"  delete {document_id}: {response.status_code} {response.text[:120]}")
        if index % 20 == 0:
            print(f"  deleted {index}/{len(document_ids)}")
    print("  waiting for cascade (documents/index)...")


def wait_empty(app: App, timeout: float = 300.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        spaces = app.get("/v1/spaces").json().get("items", [])
        counts = {item["id"]: item.get("doc_count", 0) for item in spaces}
        if not any(counts.values()):
            print("  all spaces empty")
            return
        print("  remaining:", counts)
        time.sleep(10)
    print("  WARNING: some documents are still present")


def upload(app: App, source: Path) -> tuple[int, int]:
    ready = failed = 0
    created: list[tuple[str, str, str]] = []
    for name, (space, doc_type, title) in DOCUMENTS.items():
        path = source / name
        if not path.is_file():
            print(f"  MISSING {name}")
            failed += 1
            continue
        content = path.read_bytes()
        ticket = app.post("/v1/uploads", {
            "file_name": path.name, "mime": DOCX, "size_bytes": len(content),
        })
        if ticket.status_code != 201:
            print(f"  upload ticket {name}: {ticket.status_code} {ticket.text[:150]}")
            failed += 1
            continue
        data = ticket.json()
        presigned = data["presigned_url"].replace("http://s3:9000", "http://127.0.0.1:9000")
        put = app.client.put(presigned, content=content,
                             headers={**data.get("headers", {}), "Content-Type": DOCX})
        if put.status_code not in (200, 201):
            print(f"  PUT {name}: {put.status_code} {put.text[:150]}")
            failed += 1
            continue
        created_doc = app.post("/v1/documents", {
            "upload_id": data["upload_id"], "space_id": space, "title": title, "doc_type": doc_type,
        })
        if created_doc.status_code not in (200, 201, 202):
            print(f"  create {name}: {created_doc.status_code} {created_doc.text[:200]}")
            failed += 1
            continue
        document_id = created_doc.json()["document_id"]
        created.append((document_id, space, title))
        print(f"  {space:9} <- {title} ({len(content) // 1024} KB)")

    print(f"waiting for indexing of {len(created)} documents...")
    deadline = time.time() + 420
    pending = {document_id: (space, title) for document_id, space, title in created}
    while pending and time.time() < deadline:
        for document_id in list(pending):
            status = app.get(f"/v1/documents/{document_id}/status")
            state = status.json().get("status") if status.status_code == 200 else "unknown"
            if state == "ready":
                ready += 1
                print(f"  ready: {pending[document_id][1]}")
                pending.pop(document_id)
            elif state == "failed":
                print(f"  FAILED: {pending[document_id][1]}")
                pending.pop(document_id)
                failed += 1
        if pending:
            time.sleep(5)
    for document_id, (space, title) in pending.items():
        print(f"  TIMEOUT: {space} / {title}")
        failed += 1
    return ready, failed


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default=BASE)
    parser.add_argument("--source", default=str(DEFAULT_SOURCE))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    source = Path(args.source)
    if not source.is_dir():
        print(f"source not found: {source}")
        return 1
    app = App(args.base)
    app.login()
    existing = app.get("/v1/spaces").json().get("items", [])
    print("current spaces:", [(item["id"], item.get("doc_count")) for item in existing])

    if args.dry_run:
        for name, (space, doc_type, title) in DOCUMENTS.items():
            print(f"  {space:9} {doc_type:11} {title}  <- {name}")
        return 0

    ensure_spaces(app)
    # Effective scope is cached for 60s and is not invalidated by space creation,
    # so wait until the new memberships appear in /v1/me before uploading.
    wanted = set(DEPARTMENTS)
    for attempt in range(12):
        app.login()
        spaces = set(app.get("/v1/me").json().get("spaces") or [])
        if wanted <= spaces:
            print("scope updated:", sorted(spaces))
            break
        print(f"  waiting for scope ({attempt + 1}/12): {sorted(spaces)}")
        time.sleep(10)
    else:
        print("scope did not include all departments; aborting")
        return 1

    documents = app.get("/v1/documents", limit=100).json().get("items", [])
    if documents:
        delete_documents(app, [item["id"] for item in documents])
        wait_empty(app)
    else:
        print("no existing documents")

    ready, failed = upload(app, source)
    spaces = app.get("/v1/spaces").json().get("items", [])
    print("final spaces:", [(item["id"], item.get("doc_count")) for item in spaces])
    print(f"indexed ready={ready} failed={failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
