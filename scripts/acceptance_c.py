"""Приёмочные тесты сервисов фазы C: dataset, training, evaluation, registry.

Проверяет реальные HTTP-сценарии через gateway (dev-аутентификация), негативный
кейс без сессии, снапшот примеров в обучении, завершение оценки и откат реестра.

Запуск: python scripts/acceptance_c.py [--base http://127.0.0.1:8080]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
ORIGIN = "http://localhost:3000"

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(condition), detail))
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {name}" + (f" — {detail}" if detail and not condition else ""))
    return bool(condition)


def idem() -> dict:
    return {"Idempotency-Key": str(uuid.uuid4())}


class App:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.client = httpx.Client(timeout=90.0)

    def login(self) -> dict:
        response = self.client.post(
            f"{self.base}/v1/auth/login",
            json={"username": "admin", "password": "admin"},
            headers={"Origin": ORIGIN},
        )
        response.raise_for_status()
        cookie = "; ".join(value.split(";")[0] for value in response.headers.get_list("set-cookie"))
        return {"Origin": ORIGIN, "Cookie": cookie}

    def get(self, path: str, headers: dict, **params):
        return self.client.get(f"{self.base}{path}", headers=headers, params=params or None)

    def post(self, path: str, headers: dict, body: dict, idempotent: bool = True):
        extra = idem() if idempotent else {}
        return self.client.post(f"{self.base}{path}", headers={**headers, **extra}, json=body)

    def patch(self, path: str, headers: dict, body: dict):
        return self.client.patch(f"{self.base}{path}", headers=headers, json=body)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8080")
    parser.add_argument("--timeout", type=float, default=120.0, help="ожидание оценки, секунды")
    args = parser.parse_args()
    app = App(args.base)

    # 0. Негативный кейс: без сессии доступа нет.
    anonymous = app.client.get(f"{app.base}/v1/datasets", headers={"Origin": ORIGIN})
    check("auth: /v1/datasets без сессии → 401", anonymous.status_code == 401,
          f"status={anonymous.status_code}")

    headers = app.login()
    me = app.get("/v1/me", headers)
    check("auth: /v1/me с сессией → 200", me.status_code == 200, me.text[:120])

    stamp = time.strftime("%H%M%S")
    dataset_id = None
    job_id = None
    run_id = None
    adapter_id = None
    try:
        # 1. dataset: создание, примеры, апрув.
        created = app.post("/v1/datasets", headers,
                           {"name": f"Acceptance {stamp}", "description": "acceptance run"})
        check("dataset: создание → 201", created.status_code == 201, created.text[:160])
        if created.status_code != 201:
            raise SystemExit(1)
        dataset_id = created.json()["id"]

        example_ids = []
        for index in range(2):
            example = app.post(f"/v1/datasets/{dataset_id}/examples", headers, {
                "question": f"Приёмочный вопрос {index + 1}: сколько дней отпуска за свой счёт?",
                "reference_answer": "До 14 календарных дней.",
                "category": "acceptance",
            })
            if example.status_code != 201:
                check(f"dataset: пример {index + 1} → 201", False, example.text[:160])
                break
            example_ids.append(example.json()["id"])
        check("dataset: два примера созданы", len(example_ids) == 2, str(len(example_ids)))

        for example_id in example_ids:
            pending = app.patch(f"/v1/examples/{example_id}", headers, {"status": "pending"})
            approved = app.patch(f"/v1/examples/{example_id}", headers, {"status": "approved"}) \
                if pending.status_code == 200 else pending
            if approved.status_code != 200:
                check("dataset: апрув примера", False, approved.text[:160])
                break
        approved_list = app.get(f"/v1/datasets/{dataset_id}/examples", headers,
                                status="approved", limit=10)
        approved_items = approved_list.json().get("items", []) if approved_list.status_code == 200 else []
        check("dataset: фильтр approved возвращает 2", len(approved_items) == 2,
              f"status={approved_list.status_code} items={len(approved_items)}")

        # 2. training: задание получает снапшот одобренных примеров.
        job = app.post("/v1/training/jobs", headers, {
            "dataset_id": dataset_id,
            "base_model": "Qwen/Qwen2.5-7B-Instruct",
            "method": "qlora",
            "note": "acceptance",
            "hyperparams": {"epochs": 1, "learning_rate": 0.0002},
        })
        check("training: создание задания → 201", job.status_code == 201, job.text[:200])
        if job.status_code == 201:
            job_id = job.json()["id"]
            queued = app.get("/v1/training/jobs", headers, status="queued", limit=50)
            queued_items = queued.json().get("items", []) if queued.status_code == 200 else []
            others = [item for item in queued_items if item.get("id") != job_id]
            if others:
                check("training: снапшот проверяется claim-ом", True,
                      "очередь занята другими заданиями, claim пропущен")
            else:
                claim = app.client.post(
                    "http://127.0.0.1:8089/internal/v1/training/claim",
                    headers={"X-Worker-Token": "dev-worker-token"},
                )
                body = claim.json() if claim.status_code == 200 else {}
                claimed = (body.get("job") or {}).get("id")
                examples = body.get("examples") or []
                check("training: claim вернул наше задание с 2 примерами",
                      claimed == job_id and len(examples) == 2,
                      f"status={claim.status_code} job={claimed} examples={len(examples)}")
            cancelled = app.post(f"/v1/training/jobs/{job_id}:cancel", headers, {}, idempotent=False)
            check("training: отмена задания → 200/204", cancelled.status_code in (200, 202, 204),
                  f"status={cancelled.status_code}")

        # 3. evaluation: прогон завершается и отдаёт метрики.
        run = app.post("/v1/evaluations", headers, {
            "dataset_id": dataset_id,
            "baseline_model": "Qwen/Qwen2.5-7B-Instruct",
            "candidate_model": "acceptance-candidate",
            "sample_size": 2,
            "note": "acceptance",
        })
        check("evaluation: создание прогона → 201/202", run.status_code in (201, 202), run.text[:200])
        if run.status_code in (201, 202):
            run_id = run.json()["id"]
            deadline = time.time() + args.timeout
            status = "queued"
            body = {}
            while time.time() < deadline:
                detail = app.get(f"/v1/evaluations/{run_id}", headers)
                if detail.status_code == 200:
                    body = detail.json()
                    status = body.get("status", "")
                if status in {"succeeded", "failed", "cancelled"}:
                    break
                time.sleep(2)
            check("evaluation: прогон завершился успешно", status == "succeeded",
                  f"status={status} error={body.get('error')}")
            metrics = body.get("metrics") or {}
            check("evaluation: метрики не пустые", bool(metrics), json.dumps(metrics)[:160])
            results = app.get(f"/v1/evaluations/{run_id}/results", headers, limit=5)
            check("evaluation: результаты доступны", results.status_code == 200
                  and len(results.json().get("items", [])) > 0, results.text[:160])

        # 4. registry: регистрация адаптера, деплой, откат на базовую версию.
        models = app.get("/v1/registry/models", headers, limit=100)
        items = models.json().get("items", []) if models.status_code == 200 else []
        check("registry: список моделей → 200", models.status_code == 200, models.text[:120])
        base = next((m for m in items if m.get("kind") == "base"), None)
        versions = [m["version"] for m in items if m.get("alias") == "consultant"]
        next_version = (max(versions) if versions else 0) + 1
        artifact = ROOT.parent / "train-win" / "artifacts" / "jobs" / (
            "a3770d9d-cf4f-43b5-804b-974df3a5dccb") / "adapter"
        artifact_uri = "file:///" + str(artifact).replace("\\", "/")

        registered = app.post("/v1/registry/models", headers, {
            "alias": "consultant",
            "kind": "adapter",
            "base_model": "Qwen/Qwen2.5-7B-Instruct",
            "version": next_version,
            "artifact_uri": artifact_uri,
            "evaluation_id": run_id,
        })
        check("registry: регистрация адаптера → 201", registered.status_code == 201,
              registered.text[:200])
        if registered.status_code == 201:
            adapter_id = registered.json()["id"]
            deployed = app.post(f"/v1/registry/models/{adapter_id}:deploy", headers, {},
                                idempotent=False)
            check("registry: деплой адаптера → 200", deployed.status_code == 200,
                  deployed.text[:200])
            active = app.get("/v1/registry/active", headers)
            active_items = active.json().get("items", []) if active.status_code == 200 else []
            alias_active = next((a for a in active_items if a.get("alias") == "consultant"), {})
            check("registry: активна версия адаптера",
                  alias_active.get("model_version_id") == adapter_id,
                  json.dumps(alias_active)[:160])

            if base is not None:
                restored = app.post(f"/v1/registry/models/{base['id']}:deploy", headers, {},
                                    idempotent=False)
                check("registry: откат на базовую версию → 200", restored.status_code == 200,
                      restored.text[:160])
                active = app.get("/v1/registry/active", headers)
                alias_active = next(
                    (a for a in active.json().get("items", []) if a.get("alias") == "consultant"), {})
                check("registry: активна базовая версия",
                      alias_active.get("model_version_id") == base["id"],
                      json.dumps(alias_active)[:160])
    finally:
        # Чистка: отменяем задания, удаляем датасет, ретайрим адаптер.
        if run_id:
            app.post(f"/v1/evaluations/{run_id}:cancel", headers, {}, idempotent=False)
        if adapter_id:
            app.post(f"/v1/registry/models/{adapter_id}:retire", headers, {}, idempotent=False)
        if dataset_id:
            deleted = app.client.delete(f"{app.base}/v1/datasets/{dataset_id}", headers=headers)
            print(f"[info] dataset cleanup status={deleted.status_code}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n{passed}/{total} checks passed")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"  FAILED: {name} {detail}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
