import asyncio
import base64
import io
import json
from uuid import uuid4

import pytest
from conftest import EDITOR, READER, assert_json, assert_problem, create_dataset, create_example
from openpyxl import Workbook


def encoded(file_format, content, **fields):
    return {"format": file_format, "content_base64": base64.b64encode(content).decode("ascii"), **fields}


def sample_file(file_format):
    columns = [
        "question", "reference_answer", "source_document", "source_version", "source_url",
        "category", "department", "bad_answer",
    ]
    rows = [
        [f"Question {index}?", f"Answer {index}", "Leave Policy", "3.0", "https://example.test/leave",
         "Policy", "HR", "Wrong answer"]
        for index in range(1, 7)
    ]
    if file_format == "csv":
        return ("\n".join(";".join(row) for row in [columns, *rows]) + "\n").encode("utf-8"), columns
    if file_format == "jsonl":
        records = [json.dumps(dict(zip(columns, row, strict=True))) for row in rows]
        return ("\n".join(records) + "\n").encode("utf-8"), columns
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(columns)
    for row in rows:
        worksheet.append(row)
    ignored = workbook.create_sheet("ignored")
    ignored.append(["question", "reference_answer"])
    ignored.append(["Question from second sheet", "This sheet is ignored"])
    output = io.BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue(), columns


@pytest.mark.parametrize("file_format", ["csv", "xlsx", "jsonl"])
async def test_preview_import_and_same_file_repeated(client, file_format):
    dataset = await create_dataset(client)
    path = f"/v1/datasets/{dataset['id']}"
    data, columns = sample_file(file_format)
    body = encoded(file_format, data)

    preview = await client.post(f"{path}/import:preview", headers=EDITOR, json=body)
    result = assert_json(preview, 200, "ImportPreview")
    assert result["columns"] == columns
    assert result["total_rows"] == 6
    assert [row["question"] for row in result["sample"]] == [f"Question {index}?" for index in range(1, 6)]
    assert result["suggested_mapping"] == dict(zip(columns, columns, strict=True))
    assert assert_json(await client.get(path, headers=READER), 200, "Dataset") == dataset

    job = await client.post(f"{path}/import", headers=EDITOR, json=body)
    assert assert_json(job, 202, "ImportResult") == {"created": 6, "skipped": 0, "errors": []}
    counted = assert_json(await client.get(path, headers=READER), 200, "Dataset")
    assert (counted["examples_total"], counted["examples_pending"], counted["examples_approved"]) == (6, 0, 0)
    examples = await client.get(f"{path}/examples", headers=READER)
    page = assert_json(examples, 200, "ExamplePage")["items"]
    assert len(page) == 6
    assert all(item["status"] == "draft" and item["author"] == "curator" for item in page)
    assert {item["question"] for item in page} == {f"Question {index}?" for index in range(1, 7)}
    assert all(
        item["source_document"] == "Leave Policy"
        and item["source_version"] == "3.0"
        and item["source_url"] == "https://example.test/leave"
        and item["category"] == "Policy"
        and item["department"] == "HR"
        and item["bad_answer"] == "Wrong answer"
        for item in page
    )

    job = await client.post(f"{path}/import", headers=EDITOR, json=body)
    assert assert_json(job, 202, "ImportResult") == {"created": 0, "skipped": 6, "errors": []}
    assert assert_json(await client.get(path, headers=READER), 200, "Dataset") == counted


async def test_import_mapping_existing_pairs_and_blank_rows(client):
    dataset = await create_dataset(client)
    other_dataset = await create_dataset(client, name="Second dataset")
    path = f"/v1/datasets/{dataset['id']}"
    await create_example(client, dataset["id"], question="Existing?", reference_answer="Existing answer")
    body = encoded(
        "csv",
        b"prompt;gold;team\nExisting?;Existing answer;HR\nNew?;New answer;HR\nNew?;New answer;IT\n;;\n",
        mapping={"prompt": "question", "gold": "reference_answer", "team": "department"},
    )
    result = await client.post(f"{path}/import", headers=EDITOR, json=body)
    assert assert_json(result, 202, "ImportResult") == {"created": 1, "skipped": 3, "errors": []}
    result = await client.get(f"{path}/examples", headers=READER, params={"q": "New?"})
    new_example, = assert_json(result, 200, "ExamplePage")["items"]
    assert new_example["department"] == "HR"

    result = await client.post(f"/v1/datasets/{other_dataset['id']}/import", headers=EDITOR, json=body)
    assert assert_json(result, 202, "ImportResult") == {"created": 2, "skipped": 2, "errors": []}


async def test_import_reports_invalid_rows_and_commits_valid_rows(client):
    dataset = await create_dataset(client)
    path = f"/v1/datasets/{dataset['id']}"
    body = encoded("csv", b"question,reference_answer\nMissing answer,\nValid?,Yes\n")
    response = await client.post(f"{path}/import", headers=EDITOR, json=body)
    result = assert_json(response, 202, "ImportResult")
    assert result["created"] == 1
    error, = result["errors"]
    assert error["row"] > 0
    assert error["message"]
    page = await client.get(f"{path}/examples", headers=READER)
    assert [item["question"] for item in assert_json(page, 200, "ExamplePage")["items"]] == ["Valid?"]


async def test_concurrent_imports_deduplicate_and_update_counts(client):
    dataset = await create_dataset(client)
    path = f"/v1/datasets/{dataset['id']}"
    body = encoded("jsonl", b'{"question":"Works?","reference_answer":"Yes"}\n')
    left, right = await asyncio.gather(
        client.post(f"{path}/import", headers=EDITOR, json=body),
        client.post(f"{path}/import", headers=EDITOR, json=body),
    )
    results = [assert_json(response, 202, "ImportResult") for response in (left, right)]
    assert sorted((result["created"], result["skipped"]) for result in results) == [(0, 1), (1, 0)]
    counts = assert_json(await client.get(path, headers=READER), 200, "Dataset")
    assert counts["examples_total"] == 1


async def test_import_errors_and_limits(client):
    dataset = await create_dataset(client)
    path = f"/v1/datasets/{dataset['id']}"
    missing = f"/v1/datasets/{uuid4()}"
    row_limit = encoded("csv", b"question,reference_answer\n" + b"Question?,Answer\n" * 5001)
    file_limit = encoded("csv", b"a" * (10 * 1024 * 1024 + 1))
    normal = encoded("csv", b"question,reference_answer\nQuestion?,Answer\n")
    for action in ("import", "import:preview"):
        target = f"{path}/{action}"
        assert_problem(await client.post(f"{missing}/{action}", headers=EDITOR, json=normal), 404)
        bad_base64 = {"format": "csv", "content_base64": "not base64"}
        assert_problem(await client.post(target, headers=EDITOR, json=bad_base64), 422)
        response = await client.post(target, headers=EDITOR, json=row_limit)
        assert_problem(response, 422, "IMPORT_TOO_LARGE")
        response = await client.post(target, headers=EDITOR, json=file_limit)
        assert_problem(response, 422, "IMPORT_TOO_LARGE")

    invalid_mapping = {**normal, "mapping": {"question": "editor"}}
    response = await client.post(f"{path}/import", headers=EDITOR, json=invalid_mapping)
    assert_problem(response, 422, "INVALID_MAPPING")
    assert assert_json(await client.get(path, headers=READER), 200, "Dataset") == dataset
