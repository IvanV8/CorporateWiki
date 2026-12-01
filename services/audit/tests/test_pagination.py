from datetime import UTC, datetime, timedelta

from sqlalchemy.dialects import postgresql

from app.api.auth import Principal
from app.api.routes import decode_cursor, encode_cursor
from app.db.repository import query
from app.domain.exports import csv_line


def test_cursor_keeps_precise_order_and_query_enforces_scope():
    at = datetime(2026, 12, 1, 10, 0, 0, 123456, tzinfo=UTC)
    row = {"occurred_at": at, "event_id": "event-9"}
    cursor = decode_cursor(encode_cursor(row))
    assert cursor == (at, "event-9")
    statement = query(Principal("admin", ["admin"], ["hr"]), {}, cursor)
    compiled = statement.compile(dialect=postgresql.dialect())
    assert "space_ids <@" in str(compiled)
    assert "(events.occurred_at, events.event_id) <" in str(compiled)
    assert (at, "event-8") < cursor
    assert (at - timedelta(microseconds=1), "event-99") < cursor


def test_csv_escaping_and_formula_safety():
    assert csv_line(["event_id", "details"]) == "event_id,details\r\n"
    assert csv_line(["=1+1"]).startswith("'=1+1")
    assert '"hello,world"' in csv_line(["hello,world"])
