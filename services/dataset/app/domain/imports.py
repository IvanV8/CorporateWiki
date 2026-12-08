import base64
import binascii
import csv
import io
import json
import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date, time, timedelta
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

MAX_IMPORT_BYTES = 10 * 1024 * 1024
MAX_IMPORT_ROWS = 5_000
MAX_BASE64_LENGTH = ((MAX_IMPORT_BYTES + 2) // 3) * 4
EXAMPLE_FIELDS = (
    "question",
    "reference_answer",
    "source_document",
    "source_version",
    "source_url",
    "category",
    "department",
    "bad_answer",
)

# The byte limit bounds CSV fields, including columns that will be left unmapped.
csv.field_size_limit(MAX_IMPORT_BYTES)


class ImportFileError(Exception):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ImportRow:
    number: int
    values: dict[str, object]
    error: str | None = None


@dataclass(frozen=True)
class ParsedImport:
    columns: list[str]
    rows: list[ImportRow]
    suggested_mapping: dict[str, str]

    @property
    def sample(self) -> list[dict[str, object]]:
        return [row.values for row in self.rows[:5]]


def parse_import(file_format: str, content_base64: str) -> ParsedImport:
    if len(content_base64) > MAX_BASE64_LENGTH:
        raise ImportFileError("IMPORT_TOO_LARGE", "Decoded file exceeds 10 MiB")
    try:
        data = base64.b64decode(content_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ImportFileError("INVALID_IMPORT", "File content is not valid base64") from exc
    if len(data) > MAX_IMPORT_BYTES:
        raise ImportFileError("IMPORT_TOO_LARGE", "Decoded file exceeds 10 MiB")

    match file_format:
        case "csv":
            columns, rows = _parse_csv(data)
        case "xlsx":
            columns, rows = _parse_xlsx(data)
        case "jsonl":
            columns, rows = _parse_jsonl(data)
        case _:
            raise ImportFileError("INVALID_IMPORT", "Unsupported file format")
    normalized_columns = {column.strip().casefold(): column for column in reversed(columns)}
    original_columns = set(columns)
    suggested_mapping = {
        field if field in original_columns else normalized_columns[field]: field
        for field in EXAMPLE_FIELDS
        if field in normalized_columns
    }
    return ParsedImport(columns, rows, suggested_mapping)


def _limited_rows(rows: Iterable[ImportRow]) -> list[ImportRow]:
    result = []
    for row in rows:
        if len(result) == MAX_IMPORT_ROWS:
            raise ImportFileError("IMPORT_TOO_LARGE", "File contains more than 5000 data rows")
        result.append(row)
    return result


def _check_columns(columns: list[str]) -> None:
    if len(set(columns)) != len(columns):
        raise ImportFileError("INVALID_IMPORT", "Column names must be distinct")


def _csv_delimiter(sample: str) -> str:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;").delimiter
    except csv.Error:
        # A partial final record and rows with different widths can confuse the sniffer.
        first_record = io.StringIO(sample, newline="")
        widths = {}
        for delimiter in (",", ";"):
            first_record.seek(0)
            try:
                widths[delimiter] = len(next(csv.reader(first_record, delimiter=delimiter, strict=True), []))
            except csv.Error:
                continue
        return max(widths, key=widths.__getitem__, default=",")


def _parse_csv(data: bytes) -> tuple[list[str], list[ImportRow]]:
    try:
        with (
            io.TextIOWrapper(io.BytesIO(data), encoding="utf-8-sig", newline="") as stream,
            io.TextIOWrapper(io.BytesIO(data), encoding="utf-8-sig", newline="") as raw_stream,
        ):
            delimiter = _csv_delimiter(stream.read(8192))
            stream.seek(0)
            reader = csv.DictReader(stream, delimiter=delimiter, strict=True)
            columns = reader.fieldnames or []
            _check_columns(columns)
            raw_reader = csv.reader(raw_stream, delimiter=delimiter, strict=True)
            next(raw_reader, None)
            return columns, _limited_rows(_csv_rows(reader, raw_reader))
    except UnicodeError as exc:
        raise ImportFileError("INVALID_IMPORT", "CSV content must be UTF-8") from exc
    except csv.Error as exc:
        raise ImportFileError("INVALID_IMPORT", f"Invalid CSV: {exc}") from exc


def _csv_rows(reader: csv.DictReader, records: Iterable[list[str]]) -> Iterator[ImportRow]:
    # DictReader skips blank records, so use CSV records to keep import counts and row numbers.
    for number, cells in enumerate(records, start=1):
        if not cells:
            yield ImportRow(number, {})
            continue
        values = next(reader)
        extra_values = values.pop(None, None)
        error = "Row contains more cells than the header" if extra_values else None
        yield ImportRow(number, values, error)


def _parse_xlsx(data: bytes) -> tuple[list[str], list[ImportRow]]:
    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
        try:
            if not workbook.worksheets:
                return [], []
            sheet = workbook.worksheets[0]
            sheet.reset_dimensions()
            records = sheet.iter_rows(values_only=True)
            header = next(records, ())
            width = max(
                (index for index, value in enumerate(header, start=1) if value is not None), default=0
            )
            columns = [str(value) if value is not None else "" for value in header[:width]]
            _check_columns(columns)
            return columns, _limited_rows(_xlsx_rows(columns, records))
        finally:
            workbook.close()
    except (BadZipFile, InvalidFileException, OSError, KeyError, ValueError, TypeError, SyntaxError) as exc:
        raise ImportFileError("INVALID_IMPORT", "Invalid XLSX workbook") from exc


def _xlsx_rows(columns: list[str], records: Iterable[tuple[object, ...]]) -> Iterator[ImportRow]:
    for number, cells in enumerate(records, start=1):
        values = {column: _xlsx_value(value) for column, value in zip(columns, cells, strict=False)}
        invalid_width = any(value is not None for value in cells[len(columns) :])
        error = "Row contains more cells than the header" if invalid_width else None
        yield ImportRow(number, values, error)


def _xlsx_value(value: object) -> object:
    if isinstance(value, date | time):
        return value.isoformat()
    if isinstance(value, timedelta):
        return str(value)
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Non-finite XLSX numeric value")
    return value


def _parse_jsonl(data: bytes) -> tuple[list[str], list[ImportRow]]:
    try:
        with io.TextIOWrapper(io.BytesIO(data), encoding="utf-8-sig", newline="") as stream:
            rows = _limited_rows(_jsonl_rows(stream))
    except UnicodeError as exc:
        raise ImportFileError("INVALID_IMPORT", "JSONL content must be UTF-8") from exc
    columns = list(dict.fromkeys(column for row in rows for column in row.values))
    return columns, rows


def _jsonl_rows(lines: Iterable[str]) -> Iterator[ImportRow]:
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            yield ImportRow(number, {})
            continue
        try:
            values = json.loads(line)
            if not isinstance(values, dict):
                yield ImportRow(number, {}, "Expected a JSON object")
                continue
            # Validate encodability before the row can appear in the JSON preview.
            json.dumps(values, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (ValueError, RecursionError):
            yield ImportRow(number, {}, "Invalid JSON object")
            continue
        yield ImportRow(number, values)
