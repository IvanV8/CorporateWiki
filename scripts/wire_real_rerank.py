"""Нормализация ответа llama.cpp /v1/rerank под контракт models (id, score 0..1, rank)."""

from __future__ import annotations

import io
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROVIDER = ROOT / "services" / "models" / "app" / "clients" / "provider.py"

OLD = """        result = await self.post(model, "/v1/rerank", {**payload, "model": model.id})
        try:
            return result["results"]
        except (KeyError, TypeError):
            raise ProviderError(False, "Invalid rerank response") from None"""

NEW = """        result = await self.post(model, "/v1/rerank", {**payload, "model": model.id})
        try:
            rows = result["results"]
            documents = payload.get("documents", [])
            scored = []
            for row in rows:
                index = row.get("index")
                score = row.get("relevance_score", row.get("score"))
                if not isinstance(index, int) or not 0 <= index < len(documents):
                    raise ValueError("Invalid rerank index")
                if not isinstance(score, (int, float)):
                    raise ValueError("Invalid rerank score")
                # llama.cpp returns raw logits; contract requires 0..1.
                value = float(score)
                if not 0.0 <= value <= 1.0:
                    value = 1.0 / (1.0 + math.exp(-value))
                scored.append({"id": documents[index]["id"], "index": index, "score": value})
            scored.sort(key=lambda row: -row["score"])
            top_n = payload.get("top_n")
            if isinstance(top_n, int) and top_n > 0:
                scored = scored[:top_n]
            return [
                {**row, "rank": position}
                for position, row in enumerate(scored, 1)
            ]
        except (KeyError, TypeError, ValueError):
            raise ProviderError(False, "Invalid rerank response") from None"""


def main() -> int:
    text = io.open(PROVIDER, encoding="utf-8").read()
    if "llama.cpp returns raw logits" in text:
        print("уже пропатчено")
        return 0
    if OLD not in text:
        raise SystemExit("не найден блок rerank в provider.py")
    text = text.replace(OLD, NEW, 1)
    if "\nimport math\n" not in text:
        text = text.replace("import asyncio\n", "import asyncio\nimport math\n", 1)
    io.open(PROVIDER, "w", encoding="utf-8").write(text)
    print("provider.rerank нормализован")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
