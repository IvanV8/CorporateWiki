"""G2: сквозной сценарий upload → parse → index → wiki.

Поднимает пять сервисов локально с общими dev-ключами act-токенов, загружает документ,
дожидается индексации, проверяет wiki-контент и поиск.

Требует запущенной инфраструктуры в Docker: postgres, redis, nats, s3 (moto), models-mock.
Контейнеры самих сервисов должны быть остановлены (порты 8081/8082/8084/8085/8086).

Запуск:  python scripts/e2e_g2.py
Код возврата 0 — сценарий прошёл.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
PYTHON = sys.executable
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

SERVICES = {
    "access": 8081,
    "documents": 8082,
    "retrieval": 8084,
    "ingest": 8085,
    "models": 8086,
}

EXTRA_ENV = {
    "models": {
        "MODELS_CONFIG": json.dumps(
            [
                {"id": "qwen2.5-14b-instruct", "kind": "chat", "runtime": "mock",
                 "url": "http://localhost:8090", "is_default": True},
                {"id": "bge-m3", "kind": "embedding", "runtime": "mock",
                 "url": "http://localhost:8090", "dimension": 1024, "is_default": True},
                {"id": "bge-reranker-v2-m3", "kind": "rerank", "runtime": "mock",
                 "url": "http://localhost:8090", "is_default": True},
            ]
        )
    },
    "documents": {
        "S3_ENDPOINT_URL": "http://localhost:9000",
        "S3_ACCESS_KEY": "test",
        "S3_SECRET_KEY": "test",
        "S3_BUCKET": "docs",
    },
    "ingest": {
        "S3_ENDPOINT_URL": "http://localhost:9000",
        "S3_ACCESS_KEY": "test",
        "S3_SECRET_KEY": "test",
        "S3_BUCKET": "docs",
        "MODELS_URL": "http://localhost:8090",
        "RETRIEVAL_URL": "http://localhost:8084",
        "DOCUMENTS_URL": "http://localhost:8082",
        "NATS_STREAM": "CONSULTANT",
        "EMBED_CONCURRENCY": "2",
    },
    "retrieval": {"MODELS_URL": "http://localhost:8090"},
    "access": {},
}

DATABASES = {
    "access": "access",
    "documents": "docs",
    "retrieval": "index",
    "ingest": "ingest",
}


def load_keys() -> dict:
    path = ROOT / "deploy" / "dev-keys" / "act.json"
    if not path.exists():
        subprocess.run([PYTHON, str(ROOT / "scripts" / "dev_act_keys.py")], check=True,
                       capture_output=True)
    return json.loads(path.read_text(encoding="utf-8"))


def build_env(service: str, keys: dict) -> dict:
    env = os.environ.copy()
    env.update(
        {
            "ENV": "dev",
            "LOG_LEVEL": "INFO",
            "AUTH_DEV_MODE": "true",
            "ACT_SIGNING_KID": keys["kid"],
            "ACT_PRIVATE_KEYS": json.dumps(keys["private"]),
            "ACT_KEYS": json.dumps(keys["public"]),
            "ACT_AUDIENCE": "consultant-internal",
            "DATABASE_URL": f"postgresql+asyncpg://consultant:consultant@localhost:5432/"
            f"{DATABASES.get(service, service)}",
            "REDIS_URL": "redis://localhost:6379/0",
            "NATS_URL": "nats://localhost:4222",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONPATH": str(ROOT / "services" / service),
        }
    )
    env.update(EXTRA_ENV.get(service, {}))
    return env


def wait_health(client: httpx.Client, service: str, port: int, timeout: float = 90) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if client.get(f"http://127.0.0.1:{port}/healthz", timeout=2).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(1)
    raise RuntimeError(f"{service} не поднялся на порту {port}")


def make_docx(marker: str) -> bytes:
    from docx import Document

    document = Document()
    document.add_heading("Положение об отпусках", level=1)
    document.add_paragraph("Настоящее положение определяет порядок предоставления отпусков.")
    document.add_heading("4. Отпуск без сохранения заработной платы", level=2)
    part = (
        "Работнику может быть предоставлен отпуск без сохранения заработной платы по семейным "
        "обстоятельствам и другим уважительным причинам на срок до 14 календарных дней. "
        "Указанный отпуск предоставляется по письменному заявлению работника и оформляется "
        "приказом руководителя подразделения. В стаж работы, дающий право на ежегодный "
        "основной оплачиваемый отпуск, время отпуска без сохранения заработной платы "
        "продолжительностью более 14 календарных дней не включается. "
    )
    for _ in range(12):
        document.add_paragraph(part)
    document.add_paragraph(f"Уникальный маркер документа: {marker}.")
    document.add_heading("5. Порядок оформления", level=2)
    for _ in range(12):
        document.add_paragraph(
            "Отпуск предоставляется по письменному заявлению работника и оформляется приказом "
            "руководителя подразделения. Заявление подаётся не позднее чем за три рабочих дня."
        )
    path = ROOT / ".verify-tmp" / f"g2-{marker}.docx"
    path.parent.mkdir(parents=True, exist_ok=True)
    document.save(path)
    data = path.read_bytes()
    path.unlink(missing_ok=True)
    return data


def main() -> int:
    keys = load_keys()
    processes: list[subprocess.Popen] = []
    logs_dir = ROOT / ".verify-tmp"
    logs_dir.mkdir(parents=True, exist_ok=True)

    # Чистое состояние шины: старые события в стриме переигрываются новыми consumer'ами
    # и создают ложные конфликты namespace. Для воспроизводимого E2E стрим пересоздаём.
    subprocess.run(
        [PYTHON, str(ROOT / "scripts" / "ensure_nats_stream.py"), "--recreate"],
        check=False,
        capture_output=True,
        env={**os.environ, "NATS_URL": "nats://localhost:4222"},
    )

    try:
        with httpx.Client(timeout=30.0) as client:
            for service, port in SERVICES.items():
                log = open(logs_dir / f"g2-{service}.log", "w", encoding="utf-8")  # noqa: SIM115
                proc = subprocess.Popen(
                    [PYTHON, "-m", "uvicorn", "app.main:app", "--port", str(port),
                     "--host", "127.0.0.1", "--no-access-log"],
                    cwd=ROOT / "services" / service,
                    env=build_env(service, keys),
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
                processes.append(proc)
            print("сервисы запущены, ждём healthz...")

            for service, port in SERVICES.items():
                wait_health(client, service, port)
                print(f"  {service}: ok")

            # 1. Пользователь и токен
            seed = client.post(
                "http://127.0.0.1:8081/internal/dev/users",
                json={
                    "id": "admin",
                    "email": "admin@dev.local",
                    "display_name": "admin",
                    "roles": ["admin"],
                    "spaces": ["hr"],
                },
            )
            assert seed.status_code in (200, 201), seed.text

            issued = client.post(
                "http://127.0.0.1:8081/v1/tokens:act",
                json={"subject": "admin"},
                headers={"X-Dev-Gateway": "gateway"},
            )
            assert issued.status_code == 200, issued.text
            token = issued.json()["token"]

            admin_headers = {"X-Dev-User": "admin:admin:hr", "X-Act-Token": token}

            # 2. Загрузка документа
            marker = f"маркер{uuid.uuid4().hex[:8]}"
            content = make_docx(marker)
            ticket = client.post(
                "http://127.0.0.1:8082/v1/uploads",
                json={"file_name": "otpusk.docx", "mime": DOCX_MIME, "size_bytes": len(content)},
                headers={**admin_headers, "Idempotency-Key": str(uuid.uuid4())},
            )
            assert ticket.status_code == 201, ticket.text
            upload = ticket.json()

            put = httpx.put(
                upload["presigned_url"],
                content=content,
                headers={**upload.get("headers", {}), "Content-Type": DOCX_MIME},
                timeout=30.0,
            )
            assert put.status_code in (200, 204), f"S3: {put.status_code} {put.text}"

            created = client.post(
                "http://127.0.0.1:8082/v1/documents",
                json={
                    "upload_id": upload["upload_id"],
                    "space_id": "hr",
                    "title": "Положение об отпусках (G2)",
                    "doc_type": "policy",
                },
                headers={**admin_headers, "Idempotency-Key": str(uuid.uuid4())},
            )
            assert created.status_code == 202, created.text
            document_id = created.json()["document_id"]
            print(f"документ создан: {document_id}")

            # 3. Ждём индексацию
            status, status_body = "", {}
            deadline = time.time() + 180
            while time.time() < deadline:
                response = client.get(
                    f"http://127.0.0.1:8082/v1/documents/{document_id}/status",
                    headers=admin_headers,
                )
                if response.status_code == 200:
                    status_body = response.json()
                    status = status_body.get("status", "")
                    if status in {"ready", "failed"}:
                        break
                time.sleep(2)
            print(f"статус документа: {status} ({status_body.get('stage')})")
            if status != "ready":
                jobs = client.get(
                    "http://127.0.0.1:8085/v1/jobs",
                    params={"document_id": document_id},
                    headers=admin_headers,
                )
                print("ingest jobs:", jobs.status_code, jobs.text[:800])
                for job in jobs.json().get("items", []):
                    detail = client.get(
                        f"http://127.0.0.1:8085/v1/jobs/{job['id']}", headers=admin_headers
                    )
                    print("job error:", detail.text[:800])
            assert status == "ready", f"индексация не завершилась: {status_body}"

            # 4. Wiki-контент
            content_response = client.get(
                f"http://127.0.0.1:8082/v1/documents/{document_id}/content",
                headers=admin_headers,
            )
            assert content_response.status_code == 200, content_response.text
            page = content_response.json()
            assert page["markdown"].strip(), "markdown пуст"
            assert page["chunks"], "нет якорей чанков"
            for chunk in page["chunks"]:
                assert f'id="{chunk["anchor"].lstrip("#")}"' in page["markdown"], (
                    f"якорь {chunk['anchor']} отсутствует в разметке"
                )
            print(f"wiki: {len(page['markdown'])} символов, {len(page['chunks'])} чанков")

            # 5. Поиск
            search = client.post(
                "http://127.0.0.1:8084/v1/search",
                json={"query": marker, "space_ids": ["hr"], "top_k": 5},
                headers=admin_headers,
            )
            assert search.status_code == 200, search.text
            results = search.json()["results"]
            assert results, "поиск не нашёл документ"
            assert any(marker in item.get("text", "") for item in results), (
                "в результатах нет маркера документа"
            )
            print(f"поиск: {len(results)} результатов, top-1 {results[0]['document_id']}")

            summary = {
                "document_id": document_id,
                "status": status,
                "chunks": len(page["chunks"]),
                "markdown_chars": len(page["markdown"]),
                "search_hits": len(results),
                "top_anchor": results[0]["anchor"],
            }
            print("\nG2 PASS")
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0
    finally:
        for proc in processes:
            proc.terminate()
        for proc in processes:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
