"""Генерирует (один раз) dev-ключи act-токенов и печатает их в JSON.

Использование:
    python scripts/dev_act_keys.py

Ключи лежат в deploy/dev-keys/act.json (в git не попадают) и переиспользуются
всеми сервисами, чтобы подпись access проверялась gateway/chat/retrieval.

Вывод:
    {"kid": "dev-1", "private": {"dev-1": "<PEM>"}, "public": {"dev-1": "<PEM>"}}
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEYS_FILE = ROOT / "deploy" / "dev-keys" / "act.json"
KID = "dev-1"


def generate() -> dict:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_pem = key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    return {"kid": KID, "private": {KID: private_pem}, "public": {KID: public_pem}}


def main() -> int:
    if KEYS_FILE.exists():
        data = json.loads(KEYS_FILE.read_text(encoding="utf-8"))
    else:
        data = generate()
        KEYS_FILE.parent.mkdir(parents=True, exist_ok=True)
        KEYS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    json.dump(data, sys.stdout, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
