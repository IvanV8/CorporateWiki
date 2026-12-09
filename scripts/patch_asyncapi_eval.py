"""Добавляет события evaluation.* в AsyncAPI (идемпотентно)."""

from __future__ import annotations

import io
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATH = ROOT / "contracts" / "asyncapi.yaml"

CHANNELS = """  evaluationRunCompleted:
    address: events.evaluation.run.completed.v1
    description: Прогон оценки завершён успешно
    messages:
      EvaluationRunCompleted:
        $ref: "#/components/messages/EvaluationRunCompleted"
  evaluationRunFailed:
    address: events.evaluation.run.failed.v1
    description: Прогон оценки завершился ошибкой
    messages:
      EvaluationRunFailed:
        $ref: "#/components/messages/EvaluationRunFailed"

"""

OPERATIONS = """  evaluationRunCompletedReceive:
    action: receive
    channel:
      $ref: "#/channels/evaluationRunCompleted"
    x-consumers: [audit]
  evaluationRunFailedReceive:
    action: receive
    channel:
      $ref: "#/channels/evaluationRunFailed"
    x-consumers: [audit]

"""

MESSAGES = """    EvaluationRunCompleted:
      name: EvaluationRunCompleted
      title: evaluation.run.completed.v1
      contentType: application/json
      payload:
        allOf:
          - $ref: "#/components/schemas/CloudEvent"
          - type: object
            properties:
              data:
                $ref: "./schemas/evaluation.run.completed.v1.json"
    EvaluationRunFailed:
      name: EvaluationRunFailed
      title: evaluation.run.failed.v1
      contentType: application/json
      payload:
        allOf:
          - $ref: "#/components/schemas/CloudEvent"
          - type: object
            properties:
              data:
                $ref: "./schemas/evaluation.run.failed.v1.json"
"""


def main() -> int:
    text = io.open(PATH, encoding="utf-8").read()
    if "evaluation.run.completed.v1" in text:
        print("уже добавлено")
        return 0

    text = text.replace(
        "source: { type: string, enum: [documents, ingest, chat, access, models] }",
        "source: { type: string, enum: [documents, ingest, chat, access, models, dataset, training, evaluation] }",
    )
    text = text.replace(
        'pattern: "^(documents|ingest|chat|access|models)\\.[a-z0-9.]+\\.[a-z0-9.]+\\.v[0-9]+$"',
        'pattern: "^(documents|ingest|chat|access|models|dataset|training|evaluation)'
        '\\.[a-z0-9.]+\\.[a-z0-9.]+\\.v[0-9]+$"',
    )
    text = text.replace("operations:\n", CHANNELS + "operations:\n", 1)
    text = text.replace("components:\n", OPERATIONS + "components:\n", 1)
    text = text.rstrip() + "\n" + MESSAGES
    io.open(PATH, "w", encoding="utf-8").write(text)
    print("asyncapi обновлён")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
