FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Зависимости отдельным слоем — кэш пересобирается только при их изменении.
COPY pyproject.toml ./
COPY app ./app
RUN pip install --keyring-provider disabled .
COPY alembic.ini ./
COPY migrations ./migrations

EXPOSE 8081

HEALTHCHECK --interval=10s --timeout=3s --start-period=15s --retries=3 \
    CMD python -m app.healthcheck

CMD ["python", "-m", "app.server"]
