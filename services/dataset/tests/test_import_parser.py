import base64
import json
from datetime import datetime
from io import BytesIO

import pytest
from openpyxl import Workbook

from app.domain.imports import MAX_IMPORT_BYTES, MAX_IMPORT_ROWS, ImportFileError, parse_import


def _encoded(data: str | bytes) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return base64.b64encode(data).decode("ascii")


def _xlsx(rows: list[list]) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    for row in rows:
        sheet.append(row)
    workbook.create_sheet().append(["Ignored"])
    with BytesIO() as data:
        workbook.save(data)
        workbook.close()
        return data.getvalue()


@pytest.mark.parametrize("delimiter", [",", ";"])
def test_csv_preview_keeps_blank_records_and_quoted_newlines(delimiter):
    content = (
        f"\ufeff QUESTION {delimiter}reference_answer{delimiter}meta\r\n"
        f'"one\r\ntwo"{delimiter}"a{delimiter}b"{delimiter}extra\r\n'
        f"\r\nquestion{delimiter}answer{delimiter}more\r\n"
    )
    parsed = parse_import("csv", _encoded(content))

    assert parsed.columns == [" QUESTION ", "reference_answer", "meta"]
    assert parsed.suggested_mapping == {" QUESTION ": "question", "reference_answer": "reference_answer"}
    assert [row.number for row in parsed.rows] == [1, 2, 3]
    assert parsed.sample == [
        {" QUESTION ": "one\r\ntwo", "reference_answer": f"a{delimiter}b", "meta": "extra"},
        {},
        {" QUESTION ": "question", "reference_answer": "answer", "meta": "more"},
    ]


def test_xlsx_preview_uses_first_sheet_and_json_compatible_values():
    data = _xlsx(
        [
            ["question", "reference_answer", "date"],
            ["How many?", 3, datetime(2026, 12, 8, 12, 30)],
            [],
            ["Still there?", True, None, "outside the header"],
        ]
    )
    parsed = parse_import("xlsx", _encoded(data))

    assert parsed.columns == ["question", "reference_answer", "date"]
    assert parsed.suggested_mapping == {"question": "question", "reference_answer": "reference_answer"}
    assert parsed.sample[0] == {
        "question": "How many?",
        "reference_answer": 3,
        "date": "2026-12-08T12:30:00",
    }
    assert parsed.rows[1].values == {}
    assert parsed.rows[2].error == "Row contains more cells than the header"


def test_jsonl_preview_reports_bad_rows_and_discovers_later_columns():
    content = (
        '{"question":"a\u2028b","reference_answer":"answer","extra":{"n":2}}\n'
        '\n{"department":"support"}\nfalse\n{"category":NaN}\n'
        '{"source_url":"https://example.test"}\n'
    )
    parsed = parse_import("jsonl", _encoded(content))

    assert [row.number for row in parsed.rows] == list(range(1, 7))
    assert [row.error for row in parsed.rows] == [
        None,
        None,
        None,
        "Expected a JSON object",
        "Invalid JSON object",
        None,
    ]
    assert parsed.columns == ["question", "reference_answer", "extra", "department", "source_url"]
    assert parsed.suggested_mapping == {
        "question": "question",
        "reference_answer": "reference_answer",
        "department": "department",
        "source_url": "source_url",
    }
    assert len(parsed.sample) == 5
    assert json.loads(json.dumps(parsed.sample, allow_nan=False)) == parsed.sample


@pytest.mark.parametrize(
    ("file_format", "content"),
    [
        ("csv", "??"),
        ("csv", _encoded(b"\xff")),
        ("csv", _encoded('question,reference_answer\n"unclosed')),
        ("xlsx", _encoded(b"not a workbook")),
        ("jsonl", _encoded(b"\xff")),
    ],
)
def test_invalid_file(file_format, content):
    with pytest.raises(ImportFileError) as error:
        parse_import(file_format, content)

    assert error.value.code == "INVALID_IMPORT"


@pytest.mark.parametrize("file_format", ["csv", "xlsx", "jsonl"])
def test_row_limit(file_format):
    if file_format == "csv":
        at_limit = b"question,reference_answer\n" + b"q,a\n" * MAX_IMPORT_ROWS
        over_limit = at_limit + b"\n"
    elif file_format == "xlsx":
        at_limit = _xlsx([["question", "reference_answer"]] + [["q", "a"]] * MAX_IMPORT_ROWS)
        over_limit = _xlsx([["question", "reference_answer"]] + [["q", "a"]] * (MAX_IMPORT_ROWS + 1))
    else:
        at_limit = b'{"question":"q","reference_answer":"a"}\n' * MAX_IMPORT_ROWS
        over_limit = at_limit + b"\n"

    assert len(parse_import(file_format, _encoded(at_limit)).rows) == MAX_IMPORT_ROWS
    with pytest.raises(ImportFileError) as error:
        parse_import(file_format, _encoded(over_limit))

    assert error.value.code == "IMPORT_TOO_LARGE"


def test_limit_is_applied_to_decoded_bytes():
    prefix = b"reference_answer\n"
    at_limit = prefix + b"a" * (MAX_IMPORT_BYTES - len(prefix))
    over_limit = at_limit + b"x"

    assert len(parse_import("csv", _encoded(at_limit)).rows) == 1
    assert len(_encoded(at_limit)) == len(_encoded(over_limit))
    with pytest.raises(ImportFileError) as error:
        parse_import("csv", _encoded(over_limit))

    assert error.value.code == "IMPORT_TOO_LARGE"
