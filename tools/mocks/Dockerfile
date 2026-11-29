FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY requirements.txt ./
RUN pip install -q -r requirements.txt
COPY models_mock.py ./

EXPOSE 8090
CMD ["uvicorn", "models_mock:app", "--host", "0.0.0.0", "--port", "8090"]
