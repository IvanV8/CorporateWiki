"""SQLite storage. Every request owns and closes its connection."""

import sqlite3
from contextlib import contextmanager


@contextmanager
def connect(path: str):
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def initialize(path: str) -> None:
    with connect(path) as connection:
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS echoes (
                id TEXT PRIMARY KEY,
                message TEXT NOT NULL,
                space_id TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                created_at TEXT NOT NULL,
                deleted_at TEXT
            );
            CREATE TABLE IF NOT EXISTS idempotency (
                actor TEXT NOT NULL,
                key TEXT NOT NULL,
                request_hash TEXT NOT NULL,
                echo_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (actor, key)
            );
            CREATE INDEX IF NOT EXISTS echoes_space_order
                ON echoes(space_id, created_at DESC, id DESC);
        """)
