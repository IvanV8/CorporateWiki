import hashlib
import json
from dataclasses import dataclass
from typing import Literal

Status = Literal["queued", "running", "succeeded", "failed", "cancelled"]
Verdict = Literal["ok", "wrong", "missing_source"]
TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled"})


@dataclass(frozen=True)
class CaseScore:
    baseline_answer: str
    candidate_answer: str
    baseline_ok: bool
    candidate_ok: bool
    verdict: Verdict


def hash_score(question: str, model: str) -> float:
    payload = json.dumps([question, model], ensure_ascii=True).encode()
    digest = hashlib.sha256(payload).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


def evaluate_case(
    question: str,
    expected: str,
    bad_answer: str | None,
    source_document: str | None,
    baseline_model: str,
    candidate_model: str,
) -> CaseScore:
    baseline_ok = hash_score(question, baseline_model) < 0.6
    candidate_ok = baseline_ok or (
        candidate_model != baseline_model and hash_score(question, candidate_model) < 0.4
    )
    if candidate_ok:
        verdict = "ok"
    elif source_document:
        verdict = "wrong"
    else:
        verdict = "missing_source"
    wrong_answer = bad_answer if bad_answer and bad_answer != expected else "Недостаточно данных."
    if wrong_answer == expected:
        wrong_answer = "Ответ отсутствует."
    return CaseScore(
        expected if baseline_ok else wrong_answer,
        expected if candidate_ok else wrong_answer,
        baseline_ok,
        candidate_ok,
        verdict,
    )


def calculate_metrics(
    completed: int,
    baseline_ok: int,
    candidate_ok: int,
    with_source: int,
    baseline_grounded: int,
    candidate_grounded: int,
) -> dict[str, float]:
    if completed == 0:
        return {}
    return {
        "accuracy": round(candidate_ok / completed, 4),
        "baseline_accuracy": round(baseline_ok / completed, 4),
        "groundedness": round(candidate_grounded / completed, 4),
        "baseline_groundedness": round(baseline_grounded / completed, 4),
        "citation_quality": round(candidate_grounded / with_source, 4) if with_source else 0.0,
    }
