# Локальная замена MinIO: S3-совместимый сервер на moto.
# Нужен потому, что образ minio/minio недоступен в этом окружении (pull access denied).
# Presigned PUT/GET работают, что и требуется сервису documents.

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

RUN pip install --no-cache-dir "moto[server]" boto3

EXPOSE 9000

CMD ["python", "-m", "moto.server", "-H", "0.0.0.0", "-p", "9000"]
