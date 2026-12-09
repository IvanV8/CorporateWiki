from __future__ import annotations

import io
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

for name, description in (
    ("completed", "Прогон оценки завершён успешно."),
    ("failed", "Прогон оценки завершился ошибкой."),
):
    path = ROOT / "contracts" / "schemas" / f"evaluation.run.{name}.v1.json"
    text = io.open(path, encoding="utf-8").read()
    if '"$id"' in text:
        print("уже есть", path.name)
        continue
    head = (
        '  "$id": "https://contracts.internal/schemas/'
        f'evaluation.run.{name}.v1.json",\n  "description": "{description}",\n'
    )
    text = text.replace('  "title"', head + '  "title"', 1)
    io.open(path, "w", encoding="utf-8").write(text)
    print("обновлён", path.name)
