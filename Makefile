SHELL := /bin/bash

# Предпочитаем venv, если он создан (см. tools/requirements-dev.txt)
VENV_PY := .venv/Scripts/python.exe
PY := $(if $(wildcard $(VENV_PY)),$(VENV_PY),python)

COMPOSE := docker compose -f deploy/docker-compose.yml
SERVICE ?= _template
BASE_URL ?= http://localhost:8081
export PYTHONIOENCODING := utf-8

.PHONY: help up down logs ps validate lint test mock install clean preflight acceptance surface surface-all acceptance-c venv

help:
	@echo "venv        создать .venv и поставить зависимости (tools/requirements-dev.txt)"
	@echo "up          поднять инфраструктуру (postgres, redis, nats, minio, models-mock)"
	@echo "down        остановить и удалить контейнеры"
	@echo "logs        логи контейнеров"
	@echo "validate    проверить контракты"
	@echo "preflight   проверить окружение (python, пакеты, docker, файлы, порты)"
	@echo "lint        ruff по всем сервисам"
	@echo "test        тесты сервиса: make test SERVICE=documents"
	@echo "acceptance  приёмка: make acceptance SERVICE=pilot BASE_URL=http://localhost:8095"
	@echo "surface     сверка /openapi.json с контрактом: make surface SERVICE=documents"
	@echo "mock        запустить models-mock локально (без Docker)"
	@echo "install     установить зависимости сервиса: make install SERVICE=documents"

venv:
	python -m venv .venv
	$(PY) -m pip install --keyring-provider disabled --no-input --no-cache-dir -r tools/requirements-dev.txt

preflight:
	$(PY) scripts/preflight.py

acceptance:
	$(PY) -m pytest tests/acceptance -m "$(SERVICE)" -v

surface:
	$(PY) scripts/check_contract_surface.py "$(SERVICE)" --base-url "$(BASE_URL)"

surface-all:
	$(PY) scripts/check_contract_surface.py --all

acceptance-c:
	$(PY) scripts/acceptance_c.py

up:
	$(COMPOSE) up -d --build

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f --tail=200

ps:
	$(COMPOSE) ps

validate:
	$(PY) tools/validate_contracts.py

lint:
	@for d in services/*/; do \
		[ -f "$$d/pyproject.toml" ] || continue; \
		echo "== $$d"; (cd "$$d" && $(PY) -m ruff check app tests) || exit 1; \
	done

test:
	@if [ ! -d "services/$(SERVICE)" ]; then echo "нет services/$(SERVICE)"; exit 1; fi
	cd services/$(SERVICE) && $(PY) -m pytest -q --cov=app --cov-report=term-missing

install:
	cd services/$(SERVICE) && $(PY) -m pip install --keyring-provider disabled --no-input -e ".[dev]"

mock:
	cd tools/mocks && $(PY) -m uvicorn models_mock:app --reload --port 8090

clean:
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	find . -type d -name .pytest_cache -prune -exec rm -rf {} +
