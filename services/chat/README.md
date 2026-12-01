# Chat service

RAG orchestration service, listening on **8083**. Owns only the `chat` database.
The external API is defined by `contracts/openapi/chat-service.yaml`.

## Run

From `services/chat`, using the repository virtual environment:

```powershell
..\..\.venv\Scripts\python.exe -m pip install --keyring-provider disabled -e ".[dev]"
$env:DATABASE_URL = "postgresql+asyncpg://consultant:consultant@localhost:5432/chat"
$env:AUTH_DEV_MODE = "true"
..\..\.venv\Scripts\python.exe -m alembic upgrade head
..\..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8083
```

Build with `docker build -t consultant-chat services/chat` from the repository root.
Apply migrations before starting the container; its command starts Uvicorn on 8083.

## Environment

| Variable | Local development default / purpose |
|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://consultant:consultant@localhost:5432/chat` |
| `RETRIEVAL_URL` | `http://localhost:8084` |
| `MODELS_URL` | `http://localhost:8090` |
| `DOCUMENTS_URL` | `http://localhost:8082` |
| `MODEL` | `qwen2.5-14b-instruct` |
| `NATS_URL` | `nats://localhost:4222` |
| `NATS_STREAM` | `CONSULTANT`; provisioned externally |
| `EVENTS_ENABLED` | `true`; disable only for isolated tests |
| `AUTH_DEV_MODE` | `false`; accepts `X-Dev-User` only when explicitly enabled |
| `ACT_KEYS` | JSON mapping JWT kid to public key; supplied by harness |
| `ACT_AUDIENCE`, `ACT_ISSUER` | `chat`, `access` |
| `ENV` | `dev`; production rejects development DB credentials and dev authentication |
| `LOG_LEVEL` | `INFO` |
| `REDIS_URL` | Reserved configuration; no cache or distributed fanout in this service |

JWT algorithms are restricted to EdDSA/RS256. The incoming act token is forwarded unchanged
to retrieval, models and documents. `X-Dev-User` is forwarded only in dev authentication mode.
Only internal service endpoints belong in the URL configuration.

## API examples

```bash
curl -X POST http://localhost:8083/v1/sessions \
  -H 'Content-Type: application/json' \
  -H 'X-Dev-User: alice:user:hr' \
  -H 'Idempotency-Key: 23cd2598-20b0-48b3-a9dd-240757641a1c' \
  -d '{"title":"Leave","space_ids":["hr"]}'

curl -N -X POST http://localhost:8083/v1/sessions/SESSION_ID/messages \
  -H 'Content-Type: application/json' \
  -H 'X-Dev-User: alice:user:hr' \
  -H 'Idempotency-Key: 94bc0af5-4db4-476f-b6df-55bb1846b82c' \
  -d '{"content":"How many days of annual leave are available?"}'

curl http://localhost:8083/v1/sessions/SESSION_ID/messages -H 'X-Dev-User: alice:user:hr'

curl -X POST http://localhost:8083/v1/messages/MESSAGE_ID/feedback \
  -H 'Content-Type: application/json' -H 'X-Dev-User: alice:user:hr' \
  -d '{"rating":"up"}'
```

## Stream and persistence

Success: `meta → retrieval → delta* → citation* → usage → done`.
Empty/low-score retrieval: `meta → retrieval → no_answer`, with zero model calls.
Failures after stream start emit `error` and close the stream. Idle streams send `: ping`
every 15 seconds. The API always responds with SSE, including when `stream=false` is supplied,
because the external contract defines only an SSE response.

To satisfy the zero-model-call rule even with history, an initial retrieval gates rewrite.
When it finds context and history exists, one rewrite call (temperature 0, max_tokens 120)
precedes a second retrieval. Rewrite failure retains the original search result and marks
the turn degraded. Generation uses at most six chunks and a 0.15 relevance threshold.

Document text and attributes are escaped in `<doc>` context. Numeric references are checked
incrementally, including references spanning tokens; invalid references are removed from both
the outgoing deltas and stored content. `invalid_citation_total` records removals.

The assistant message, citations and completion outbox event commit together before `done`.
Events contain the question's SHA-256 and character count, never the question text.
Client disconnect cancels and joins the upstream task, closes the HTTP stream, then persists
the partial answer as `error`/`degraded=true` in a shielded transaction, logging `cancelled=true`.
Repeated completed POSTs replay persisted data; an in-progress request returns 409. Different
payloads sharing a key return 409. Sessions serialize active turns and reject deletion while busy.

The event worker consumes `documents.deleted.v1`, deduplicates `event_id` transactionally,
records deletion tombstones and hides deleted citations. Outbox and consumer retries use backoff,
five attempts and a DLQ table; `chat_dead_letters_total` records exhaustion. JetStream provisioning
belongs to infrastructure. No other service database is queried.

`/healthz` checks process liveness. `/readyz` checks migrated DB, workers, retrieval and models readiness.
Documents metadata is optional and its outage is handled as a degraded answer.
`/metrics` exposes Prometheus metrics; logs are JSON with `trace_id`.

## Verification

Tests are provided but were not run during implementation, as requested.

```powershell
# Unit/API authentication checks; integration tests skip without an explicit database URL.
..\..\.venv\Scripts\python.exe -m pytest -q

# Integration fixtures create/drop an isolated random schema, only in database chat.
$env:CHAT_TEST_DATABASE_URL = "postgresql+asyncpg://consultant:consultant@localhost:5432/chat"
..\..\.venv\Scripts\python.exe -m pytest --cov=app.domain --cov-report=term-missing
```

Integration coverage includes applying migrations twice, API schema validation, scope/ownership,
SSE ordering, empty retrieval with history, rewrite degradation, request idempotency, question
privacy, document deletion deduplication and cancellation persistence. Container smoke and the
repository acceptance suite are left to the lead's harness.
