"""G3: вопрос → ответ с цитатой, которая ведёт на реальный фрагмент wiki.

Поднимает access, documents, retrieval, ingest, models, chat локально с общими ключами,
загружает документ, дожидается индексации, задаёт вопрос через SSE и проверяет, что
цитата ссылается на существующий якорь в wiki-странице. Затем проверяет честный отказ.

Запуск: python scripts/e2e_g3.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))

from e2e_g2 import (  # noqa: E402
    DOCX_MIME,
    EXTRA_ENV,
    PYTHON,
    ROOT,
    build_env,
    load_keys,
    make_docx,
    wait_health,
)

SERVICES = {
    "access": 8081,
    "documents": 8082,
    "chat": 8083,
    "retrieval": 8084,
    "ingest": 8085,
    "models": 8086,
}

EXTRA_ENV = {
    **EXTRA_ENV,
    "chat": {
        "RETRIEVAL_URL": "http://localhost:8084",
        "MODELS_URL": "http://localhost:8090",
        "DOCUMENTS_URL": "http://localhost:8082",
        "NATS_STREAM": "CONSULTANT",
    },
}


def sse_events(response: httpx.Response) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    name = None
    for line in response.iter_lines():
        if not line:
            name = None
            continue
        if line.startswith("event:"):
            name = line[len("event:"):].strip()
        elif line.startswith("data:") and name:
            payload = line[len("data:"):].strip()
            try:
                events.append((name, json.loads(payload)))
            except json.JSONDecodeError:
                events.append((name, {"raw": payload}))
    return events


def main() -> int:
    keys = load_keys()
    processes: list[subprocess.Popen] = []
    logs = ROOT / ".verify-tmp"
    logs.mkdir(parents=True, exist_ok=True)

    subprocess.run(
        [PYTHON, str(ROOT / "scripts" / "ensure_nats_stream.py"), "--recreate"],
        check=False,
        capture_output=True,
        env={**os.environ, "NATS_URL": "nats://localhost:4222"},
    )

    try:
        for service, port in SERVICES.items():
            env = build_env(service, keys)
            if (ROOT / "services" / service / "alembic.ini").exists():
                subprocess.run(
                    [PYTHON, "-m", "alembic", "upgrade", "head"],
                    cwd=ROOT / "services" / service,
                    env=env,
                    check=False,
                    capture_output=True,
                )
            log = open(logs / f"g3-{service}.log", "w", encoding="utf-8")  # noqa: SIM115
            processes.append(
                subprocess.Popen(
                    [PYTHON, "-m", "uvicorn", "app.main:app", "--port", str(port),
                     "--host", "127.0.0.1", "--no-access-log"],
                    cwd=ROOT / "services" / service,
                    env=env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
            )

        with httpx.Client(timeout=60.0) as client:
            for service, port in SERVICES.items():
                wait_health(client, service, port)
            print("сервисы подняты")

            seed = client.post(
                "http://127.0.0.1:8081/internal/dev/users",
                json={"id": "admin", "email": "admin@dev.local", "display_name": "admin",
                      "roles": ["admin"], "spaces": ["hr"]},
            )
            assert seed.status_code in (200, 201, 409), seed.text

            issued = client.post(
                "http://127.0.0.1:8081/v1/tokens:act",
                json={"subject": "admin"},
                headers={"X-Dev-Gateway": "gateway"},
            )
            assert issued.status_code == 200, issued.text
            token = issued.json()["token"]
            headers = {"X-Dev-User": "admin:admin:hr", "X-Act-Token": token}

            # Документ для контекста
            marker = f"маркер{uuid.uuid4().hex[:8]}"
            content = make_docx(marker)
            ticket = client.post(
                "http://127.0.0.1:8082/v1/uploads",
                json={"file_name": "otpusk.docx", "mime": DOCX_MIME, "size_bytes": len(content)},
                headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
            )
            assert ticket.status_code == 201, ticket.text
            upload = ticket.json()
            put = httpx.put(
                upload["presigned_url"], content=content,
                headers={**upload.get("headers", {}), "Content-Type": DOCX_MIME},
                timeout=30.0,
            )
            assert put.status_code in (200, 204), put.text

            created = client.post(
                "http://127.0.0.1:8082/v1/documents",
                json={"upload_id": upload["upload_id"], "space_id": "hr",
                      "title": "Положение об отпусках (G3)", "doc_type": "policy"},
                headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
            )
            assert created.status_code == 202, created.text
            document_id = created.json()["document_id"]

            status = ""
            for _ in range(90):
                body = client.get(
                    f"http://127.0.0.1:8082/v1/documents/{document_id}/status", headers=headers
                ).json()
                status = body.get("status", "")
                if status in {"ready", "failed"}:
                    break
                import time
                time.sleep(2)
            assert status == "ready", f"документ не готов: {status}"
            print(f"документ проиндексирован: {document_id}")

            # Сессия и вопрос
            session = client.post(
                "http://127.0.0.1:8083/v1/sessions",
                json={"title": "G3", "space_ids": ["hr"]},
                headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
            )
            assert session.status_code == 201, session.text
            session_id = session.json()["id"]

            with client.stream(
                "POST",
                f"http://127.0.0.1:8083/v1/sessions/{session_id}/messages",
                json={"content": "Какой порядок предоставления отпуска без сохранения зарплаты?"},
                headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
            ) as response:
                assert response.status_code == 200, response.read().decode(errors="replace")
                events = sse_events(response)

            names = [name for name, _ in events]
            print("SSE:", names[:12], "... всего", len(names))
            assert names[0] == "meta", names[:5]
            assert "retrieval" in names, names
            assert "citation" in names, "ответ без цитат"
            assert names[-1] == "done", names[-5:]
            citations = [data for name, data in events if name == "citation"]
            first = citations[0]
            print(f"ответ: {len([n for n in names if n == 'delta'])} токенов, "
                  f"{len(citations)} цитат")

            # Цитата должна вести на реальный фрагмент wiki
            page = client.get(
                f"http://127.0.0.1:8082/v1/documents/{first['document_id']}/content",
                headers=headers,
            )
            assert page.status_code == 200, page.text
            markdown = page.json()["markdown"]
            anchor_id = first["anchor"].lstrip("#")
            assert f'id="{anchor_id}"' in markdown, "цитата ведёт на несуществующий якорь"
            print(f"цитата ведёт на {first['document_id']} {first['anchor']} — якорь найден")

            # Честный отказ без генерации
            with client.stream(
                "POST",
                f"http://127.0.0.1:8083/v1/sessions/{session_id}/messages",
                json={"content": "квантовый туман на Марсе в 3025 году"},
                headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
            ) as response:
                events2 = sse_events(response)
            names2 = [name for name, _ in events2]
            assert "no_answer" in names2, names2
            assert not [n for n in names2 if n == "delta"], "при отказе не должно быть генерации"

            summary = {
                "document_id": document_id,
                "session_id": session_id,
                "citations": len(citations),
                "top_anchor": first["anchor"],
                "no_answer": True,
            }
            print("\nG3 PASS")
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
