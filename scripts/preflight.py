"""Preflight окружения перед разработкой.

Проверяет то, что раньше всего ломает работу агентов: версию Python, Docker daemon,
наличие зависимостей, ключевых файлов и свободные порты.
Запуск: .venv\\Scripts\\python scripts/preflight.py   (или python, если venv нет)
Код возврата 1 — есть блокеры.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import socket
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

REQUIRED_FILES = [
    "AGENTS.md",
    "ARCHITECTURE.md",
    "contracts/openapi/pilot-service.yaml",
    "contracts/openapi/documents-service.yaml",
    "deploy/docker-compose.yml",
    "services/_template/pyproject.toml",
    "tools/mocks/models_mock.py",
    "tools/requirements-dev.txt",
]

# Пакеты по назначению: пилот + волна 1.
PACKAGES = {
    "сервер": ["fastapi", "uvicorn", "pydantic", "pydantic_settings"],
    "тесты": ["pytest", "pytest_asyncio", "httpx"],
    "сервисы": ["sqlalchemy", "asyncpg", "alembic", "jwt", "structlog", "prometheus_client"],
    "линт": ["ruff"],
}

PORTS = {5432: "postgres", 6379: "redis", 4222: "nats", 9000: "minio", 8090: "models-mock"}
PORTS_BY_NAME = {name: port for port, name in PORTS.items()}


def run(command: list[str], timeout: int = 25) -> tuple[int, str]:
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return 127, "команда не найдена"
    except subprocess.TimeoutExpired:
        return 124, "таймаут"
    # Склеиваем оба потока: docker пишет ошибку в stderr, а stdout может быть пустой строкой.
    return result.returncode, f"{result.stdout}\n{result.stderr}".strip()


def check_python() -> tuple[bool, str]:
    major, minor = sys.version_info[:2]
    venv = sys.prefix != sys.base_prefix
    suffix = "" if venv else " · venv не активен (используй .venv\\Scripts\\python.exe)"
    return (major, minor) >= (3, 12), f"Python {major}.{minor}{suffix}"


def check_packages() -> tuple[bool, str]:
    missing: list[str] = []
    for names in PACKAGES.values():
        for name in names:
            if importlib.util.find_spec(name) is None:
                missing.append(name)
    if missing:
        return False, "нет пакетов: " + ", ".join(sorted(missing)) + " → установи tools/requirements-dev.txt"
    total = sum(len(names) for names in PACKAGES.values())
    return True, f"{total} пакетов на месте"


def check_docker() -> tuple[str, str]:
    if not shutil.which("docker"):
        return "fail", "docker CLI не найден"
    # `docker info --format` возвращает 0 и при мёртвом демоне — проверяем версию сервера.
    code, output = run(["docker", "version", "--format", "{{.Server.Version}}"])
    version = output.strip().splitlines()[0].strip() if output.strip() else ""
    if code == 0 and version:
        return "ok", f"docker daemon {version}"
    if "permission denied" in output.lower():
        # Песочница DSH не даёт дочерним процессам открыть named pipe Docker.
        return "warn", "docker работает, но pipe недоступен из этого процесса (песочница) — проверь вручную: docker ps"
    return "fail", "docker daemon недоступен — запусти Docker Desktop"


def check_files() -> tuple[bool, str]:
    missing = [name for name in REQUIRED_FILES if not os.path.exists(os.path.join(ROOT, name))]
    if missing:
        return False, "нет файлов: " + ", ".join(missing)
    return True, f"{len(REQUIRED_FILES)} ключевых файлов на месте"


def check_env() -> tuple[bool, str]:
    if os.path.exists(os.path.join(ROOT, ".env")):
        return True, ".env есть"
    return True, ".env отсутствует (скопируй .env.example) — не блокер"


def port_state(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def check_ports() -> tuple[bool, str]:
    busy = [name for name in PORTS_BY_NAME if port_state(PORTS_BY_NAME[name])]
    if busy:
        return True, "заняты (вероятно, уже запущены): " + ", ".join(
            f"{name}:{PORTS_BY_NAME[name]}" for name in busy
        )
    return True, "все свободны"


def main() -> int:
    blockers: list[str] = []
    print("Preflight окружения\n" + "-" * 58)

    for check in (check_python, check_packages, check_files, check_env, check_ports):
        ok, message = check()
        print(("OK   " if ok else "FAIL ") + message)
        if not ok:
            blockers.append(message)

    # Docker — трёхзначный статус: недоступность pipe из песочницы не блокер.
    status, message = check_docker()
    print({"ok": "OK   ", "warn": "WARN "}.get(status, "FAIL ") + message)
    if status == "fail":
        blockers.append(message)

    print("-" * 58)
    if blockers:
        print(f"Блокеров: {len(blockers)}. Исправь их до запуска агентов.")
        return 1

    print("Окружение готово. Следующий шаг: пилот (prompts/codex/pilot.md).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
