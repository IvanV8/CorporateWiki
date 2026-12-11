"""L1: сверка рантайм-схемы сервиса с закоммиченным контрактом.

Проверяет, что реализованы все пути и operationId из contracts/openapi/*.yaml.
Лишние эндпоинты (например, /internal/dev/*) не считаются ошибкой — только предупреждением.

Использование:
    python scripts/check_contract_surface.py documents --base-url http://localhost:8082
    python scripts/check_contract_surface.py --all
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from validate_contracts import Parser  # noqa: E402

CONTRACTS = {
    "pilot": "contracts/openapi/pilot-service.yaml",
    "access": "contracts/openapi/access-service.yaml",
    "documents": "contracts/openapi/documents-service.yaml",
    "ingest": "contracts/openapi/ingest-service.yaml",
    "retrieval": "contracts/openapi/retrieval-service.yaml",
    "chat": "contracts/openapi/chat-service.yaml",
    "models": "contracts/openapi/models-service.yaml",
    "audit": "contracts/openapi/audit-service.yaml",
    "dataset": "contracts/openapi/dataset-service.yaml",
    "training": "contracts/openapi/training-service.yaml",
    "evaluation": "contracts/openapi/evaluation-service.yaml",
    "registry": "contracts/openapi/registry-service.yaml",
    "gateway": "contracts/openapi/gateway-public.yaml",
}

DEFAULT_URLS = {
    "pilot": "http://localhost:8095",
    "access": "http://localhost:8081",
    "documents": "http://localhost:8082",
    "chat": "http://localhost:8083",
    "retrieval": "http://localhost:8084",
    "ingest": "http://localhost:8085",
    "models": "http://localhost:8086",
    "audit": "http://localhost:8087",
    "dataset": "http://localhost:8088",
    "training": "http://localhost:8089",
    "evaluation": "http://localhost:8091",
    "registry": "http://localhost:8092",
    "gateway": "http://localhost:8080",
}

METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
# pilot не входит в текущий compose-стенд: проверяется только явным указанием.
OPTIONAL = {"pilot"}


def load_contract(service: str) -> dict:
    path = os.path.join(ROOT, CONTRACTS[service])
    with open(path, encoding="utf-8") as handle:
        return Parser(handle.read(), path).parse()


def fetch_runtime(url: str) -> dict:
    with urllib.request.urlopen(f"{url.rstrip('/')}/openapi.json", timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))


def surface(doc: dict) -> tuple[set[tuple[str, str]], dict[str, str]]:
    operations: set[tuple[str, str]] = set()
    ids: dict[str, str] = {}
    for path, item in (doc.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        for method, op in item.items():
            if method not in METHODS or not isinstance(op, dict):
                continue
            operations.add((method, path))
            operation_id = op.get("operationId")
            if operation_id:
                ids[operation_id] = f"{method.upper()} {path}"
    return operations, ids


def check(service: str, base_url: str) -> list[str]:
    problems: list[str] = []
    contract = load_contract(service)
    try:
        runtime = fetch_runtime(base_url)
    except Exception as exc:  # noqa: BLE001
        return [f"{service}: не удалось получить /openapi.json с {base_url}: {exc}"]

    contract_ops, contract_ids = surface(contract)
    runtime_ops, runtime_ids = surface(runtime)

    missing_ops = sorted(contract_ops - runtime_ops)
    extra_ops = sorted(runtime_ops - contract_ops)
    missing_ids = sorted(set(contract_ids) - set(runtime_ids))

    for method, path in missing_ops:
        problems.append(f"{service}: не реализован {method.upper()} {path}")
    for operation_id in missing_ids:
        problems.append(f"{service}: отсутствует operationId {operation_id} ({contract_ids[operation_id]})")
    for method, path in extra_ops:
        print(f"WARN {service}: лишний эндпоинт {method.upper()} {path} (допустимо для /internal)")

    if not problems:
        print(f"OK   {service}: {len(contract_ops)} операций совпадают с контрактом")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", nargs="?", choices=sorted(CONTRACTS))
    parser.add_argument("--base-url", default=None)
    parser.add_argument("--all", action="store_true")
    args = parser.parse_args()

    targets: list[str]
    if args.all:
        targets = [service for service in CONTRACTS if service not in OPTIONAL]
        if OPTIONAL:
            print(f"SKIP {', '.join(sorted(OPTIONAL))}: not part of the current stack")
    elif args.service:
        targets = [args.service]
    else:
        parser.error("укажи сервис или --all")

    problems: list[str] = []
    for service in targets:
        url = args.base_url or DEFAULT_URLS[service]
        problems.extend(check(service, url))

    if problems:
        print("\nРАСХОЖДЕНИЯ:")
        for problem in problems:
            print(" -", problem)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
