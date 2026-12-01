"""Готовит deploy/dev-keys.env для docker compose.

PEM-ключи содержат переводы строк, а переменные окружения — нет. Поэтому JSON
сериализуется с экранированными `\\n`: pydantic получает корректную строку,
а compose видит однострочное значение.

Запуск: python scripts/dev_keys_env.py
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEYS = ROOT / "deploy" / "dev-keys" / "act.json"
TARGET = ROOT / "deploy" / "dev-keys.env"


def main() -> int:
    if not KEYS.exists():
        subprocess.run([sys.executable, str(ROOT / "scripts" / "dev_act_keys.py")], check=True,
                       capture_output=True)
    data = json.loads(KEYS.read_text(encoding="utf-8"))

    lines = [
        f"ACT_SIGNING_KID={data['kid']}",
        "ACT_PRIVATE_KEYS=" + json.dumps(data["private"], separators=(",", ":")),
        "ACT_KEYS=" + json.dumps(data["public"], separators=(",", ":")),
        "ACT_AUDIENCE=consultant-internal",
    ]
    TARGET.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"записано {TARGET.name}: kid={data['kid']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
