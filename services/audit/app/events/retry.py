"""Audit-owned disk queue, independent of PostgreSQL availability. Mount its directory persistently."""

import asyncio
import json
import sqlite3
import time
from pathlib import Path


class RetryStore:
    def __init__(self, path):
        self.path = path

    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA synchronous=FULL")
        return connection

    def initialize(self):
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(
                "CREATE TABLE IF NOT EXISTS retry (event_id TEXT PRIMARY KEY, "
                "event TEXT NOT NULL, attempts INTEGER NOT NULL, next_at REAL NOT NULL, error TEXT)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS dlq (event_id TEXT PRIMARY KEY, "
                "event TEXT NOT NULL, attempts INTEGER NOT NULL, error TEXT, created_at REAL NOT NULL)"
            )

    def enqueue_sync(self, event, error):
        # Only the normalized, sanitized audit representation is ever persisted.
        with self._connect() as db:
            exists = db.execute("SELECT 1 FROM dlq WHERE event_id=?", (event.event_id,)).fetchone()
            if exists:
                return False
            result = db.execute(
                "INSERT INTO retry VALUES (?, ?, 1, ?, ?) ON CONFLICT(event_id) DO NOTHING",
                (event.event_id, event.model_dump_json(exclude_none=True), time.time() + 1, error),
            )
            return result.rowcount == 1

    async def enqueue(self, event, error):
        return await asyncio.to_thread(self.enqueue_sync, event, error)

    def due(self):
        with self._connect() as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM retry WHERE next_at<=? ORDER BY next_at LIMIT 50", (time.time(),)
                )
            ]

    def succeeded(self, event_id):
        with self._connect() as db:
            db.execute("DELETE FROM retry WHERE event_id=?", (event_id,))

    def failed(self, row, error):
        attempts = row["attempts"] + 1
        with self._connect() as db:
            if attempts >= 5:
                db.execute(
                    "INSERT INTO dlq VALUES (?, ?, ?, ?, ?) ON CONFLICT(event_id) DO NOTHING",
                    (row["event_id"], row["event"], attempts, error, time.time()),
                )
                db.execute("DELETE FROM retry WHERE event_id=?", (row["event_id"],))
            else:
                db.execute(
                    "UPDATE retry SET attempts=?, next_at=?, error=? WHERE event_id=?",
                    (attempts, time.time() + 2 ** (attempts - 1), error, row["event_id"]),
                )
        return attempts >= 5

    def invalid(self, event_id, digest):
        # Invalid envelopes cannot be normalized: retain a diagnostic hash, never their raw text.
        with self._connect() as db:
            db.execute(
                "INSERT INTO dlq VALUES (?, ?, 5, 'INVALID_CLOUD_EVENT', ?) ON CONFLICT(event_id) DO NOTHING",
                (event_id, json.dumps({"sha256": digest}), time.time()),
            )

    def depths(self):
        with self._connect() as db:
            return (
                db.execute("SELECT count(*) FROM retry").fetchone()[0],
                db.execute("SELECT count(*) FROM dlq").fetchone()[0],
            )
