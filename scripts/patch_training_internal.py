"""Добавляет внутренние эндпоинты воркера в контракт training (идемпотентно)."""

from __future__ import annotations

import io
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATH = ROOT / "contracts" / "openapi" / "training-service.yaml"

PATHS = """  /internal/v1/training/claim:
    post:
      tags: [internal]
      operationId: training.claimJob
      summary: Забрать задание из очереди (воркер)
      parameters: [{ $ref: "#/components/parameters/WorkerToken" }]
      responses:
        "200":
          description: Задание и снапшот примеров
          content:
            application/json:
              schema: { $ref: "#/components/schemas/ClaimResponse" }
        "204": { description: Очередь пуста }
        "401": { $ref: "#/components/responses/Problem" }

  /internal/v1/training/jobs/{jobId}:progress:
    parameters: [{ $ref: "#/components/parameters/JobId" }]
    post:
      tags: [internal]
      operationId: training.reportProgress
      summary: Сообщить прогресс шага (воркер)
      parameters:
        - $ref: "#/components/parameters/WorkerToken"
        - $ref: "#/components/parameters/JobId"
      requestBody:
        required: true
        content:
          application/json:
            schema: { $ref: "#/components/schemas/ProgressRequest" }
      responses:
        "200":
          description: Принято
          content:
            application/json:
              schema: { $ref: "#/components/schemas/Job" }
        "401": { $ref: "#/components/responses/Problem" }
        "409": { $ref: "#/components/responses/Problem" }

  /internal/v1/training/jobs/{jobId}:finish:
    parameters: [{ $ref: "#/components/parameters/JobId" }]
    post:
      tags: [internal]
      operationId: training.finishJob
      summary: Завершить задание (воркер)
      parameters:
        - $ref: "#/components/parameters/WorkerToken"
        - $ref: "#/components/parameters/JobId"
      requestBody:
        required: true
        content:
          application/json:
            schema: { $ref: "#/components/schemas/FinishRequest" }
      responses:
        "200":
          description: Задание завершено
          content:
            application/json:
              schema: { $ref: "#/components/schemas/Job" }
        "401": { $ref: "#/components/responses/Problem" }
        "409": { $ref: "#/components/responses/Problem" }

"""

PARAMETERS = """    WorkerToken:
      name: X-Worker-Token
      in: header
      required: true
      description: Сервисный токен воркера (env WORKER_TOKEN)
      schema: { type: string }
"""

SCHEMAS = """    TrainingExample:
      type: object
      required: [question, reference_answer]
      properties:
        question: { type: string }
        reference_answer: { type: string }
        source_document: { type: string, nullable: true }
        source_version: { type: string, nullable: true }
        category: { type: string, nullable: true }
        department: { type: string, nullable: true }

    ClaimResponse:
      type: object
      required: [job, examples]
      properties:
        job: { $ref: "#/components/schemas/Job" }
        examples:
          type: array
          items: { $ref: "#/components/schemas/TrainingExample" }

    ProgressRequest:
      type: object
      required: [step, total_steps]
      properties:
        step: { type: integer, minimum: 0 }
        total_steps: { type: integer, minimum: 0 }
        epoch: { type: number, minimum: 0 }
        loss: { type: number, nullable: true }
        val_loss: { type: number, nullable: true }
        gpu_mem_gb: { type: number, nullable: true }
        message: { type: string, maxLength: 500 }

    FinishRequest:
      type: object
      required: [status]
      properties:
        status: { type: string, enum: [succeeded, failed] }
        artifact_uri: { type: string, maxLength: 500 }
        error: { type: string, maxLength: 2000 }
        examples_trained: { type: integer, minimum: 0 }
"""


def main() -> int:
    text = io.open(PATH, encoding="utf-8-sig").read()
    if "training.claimJob" in text:
        print("уже добавлено")
        return 0

    text = text.replace("components:\n", PATHS + "components:\n", 1)
    text = text.replace(
        "  parameters:\n    JobId:\n",
        "  parameters:\n" + PARAMETERS + "    JobId:\n",
        1,
    )
    text = text.replace(
        "  schemas:\n    Problem:\n",
        "  schemas:\n" + SCHEMAS + "    Problem:\n",
        1,
    )
    io.open(PATH, "w", encoding="utf-8").write(text)
    print("training internal endpoints добавлены")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
