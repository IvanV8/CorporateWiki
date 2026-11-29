-- Одна БД на сервис: изоляция данных без отдельного кластера.
-- Права выдаются сервисным ролям; пересечений нет (см. AGENTS.md §2.1).

CREATE DATABASE access;
CREATE DATABASE docs;
CREATE DATABASE chat;
CREATE DATABASE index;
CREATE DATABASE ingest;
CREATE DATABASE audit;

-- pgvector нужен только retrieval (БД index).
\connect index
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

\connect access
CREATE EXTENSION IF NOT EXISTS pg_trgm;

\connect docs
CREATE EXTENSION IF NOT EXISTS pg_trgm;
