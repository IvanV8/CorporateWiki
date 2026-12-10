"""Постоянный S3-совместимый сервер для dev-стенда.

Заменяет moto (который хранит объекты только в памяти и теряет их при рестарте).
Поддерживает операции, которые нужны сервисам documents/ingest:

  HEAD   /{bucket}                          head_bucket
  PUT    /{bucket}                          create_bucket
  PUT    /{bucket}/{key}                    put_object (presigned PUT)
  PUT    /{bucket}/{key} + x-amz-copy-source copy_object
  HEAD   /{bucket}/{key}                    head_object
  GET    /{bucket}/{key}                    get_object
  DELETE /{bucket}/{key}                    delete_object
  GET    /health                            healthcheck

Данные лежат в DATA_DIR (volume), перезапуск контейнера их не теряет.
Подпись запросов не проверяется: сервис только для локальной разработки.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

DATA_DIR = Path(os.environ.get("S3_DATA_DIR", "/data"))
DEFAULT_REGION = "us-east-1"


def bucket_dir(bucket: str) -> Path:
    return DATA_DIR / "buckets" / bucket


def object_path(bucket: str, key: str) -> Path:
    target = bucket_dir(bucket) / "objects" / key
    root = (bucket_dir(bucket) / "objects").resolve()
    resolved = target.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("Path traversal")
    return resolved


def meta_path(bucket: str, key: str) -> Path:
    return object_path(bucket, key).with_name(object_path(bucket, key).name + ".meta.json")


def etag(data: bytes) -> str:
    return '"' + hashlib.md5(data).hexdigest() + '"'  # noqa: S324 - ETag, не криптография


def xml_error(code: str, message: str, status: int) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f"<Error><Code>{code}</Code><Message>{message}</Message></Error>"
    ).encode()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass

    def _send(self, status: int, body: bytes = b"", headers: dict | None = None) -> None:
        headers = headers or {}
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        if "Content-Length" not in headers:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _split(self) -> tuple[str, str]:
        parsed = urlparse(self.path)
        parts = parsed.path.lstrip("/").split("/", 1)
        bucket = unquote(parts[0]) if parts and parts[0] else ""
        key = unquote(parts[1]) if len(parts) > 1 else ""
        return bucket, key

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _store_meta(self, bucket: str, key: str, content_type: str, body: bytes) -> None:
        meta = {"content_type": content_type, "etag": etag(body), "size": len(body)}
        meta_path(bucket, key).write_text(json.dumps(meta), encoding="utf-8")

    # ---- HEAD ----
    def do_HEAD(self) -> None:  # noqa: N802
        bucket, key = self._split()
        if not bucket:
            self._send(400, xml_error("InvalidRequest", "Bucket required", 400))
            return
        if not bucket_dir(bucket).is_dir():
            self._send(404, xml_error("NoSuchBucket", "Bucket not found", 404))
            return
        if not key:
            self._send(200, headers={"x-amz-bucket-region": DEFAULT_REGION})
            return
        path = object_path(bucket, key)
        if not path.is_file():
            self._send(404, xml_error("NoSuchKey", "Key not found", 404))
            return
        body = path.read_bytes()
        meta = self._meta(bucket, key)
        self._send(
            200,
            headers={
                "Content-Type": meta.get("content_type", "application/octet-stream"),
                "Content-Length": str(len(body)),
                "ETag": meta.get("etag", etag(body)),
                "Accept-Ranges": "bytes",
            },
        )

    def _meta(self, bucket: str, key: str) -> dict:
        try:
            return json.loads(meta_path(bucket, key).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    # ---- GET ----
    def do_GET(self) -> None:  # noqa: N802
        if self.path.split("?")[0] == "/health":
            self._send(200, b"ok")
            return
        bucket, key = self._split()
        if not key:
            self._send(400, xml_error("InvalidRequest", "Key required", 400))
            return
        path = object_path(bucket, key)
        if not path.is_file():
            self._send(404, xml_error("NoSuchKey", "Key not found", 404))
            return
        body = path.read_bytes()
        meta = self._meta(bucket, key)
        self._send(
            200,
            body,
            {
                "Content-Type": meta.get("content_type", "application/octet-stream"),
                "ETag": meta.get("etag", etag(body)),
            },
        )

    # ---- PUT ----
    def do_PUT(self) -> None:  # noqa: N802
        bucket, key = self._split()
        if not bucket:
            self._send(400, xml_error("InvalidRequest", "Bucket required", 400))
            return
        copy_source = self.headers.get("x-amz-copy-source")
        if not key and copy_source is None:
            self._read_body()  # CreateBucketConfiguration
            bucket_dir(bucket).mkdir(parents=True, exist_ok=True)
            self._send(200, headers={"Location": f"/{bucket}"})
            return
        if copy_source is not None:
            self._copy(bucket, key, copy_source)
            return

        body = self._read_body()
        destination = object_path(bucket, key)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(body)
        self._store_meta(bucket, key, self.headers.get("Content-Type", "application/octet-stream"), body)
        self._send(200, headers={"ETag": etag(body)})

    def _copy(self, bucket: str, key: str, copy_source: str) -> None:
        source = unquote(copy_source).lstrip("/")
        if "/" not in source:
            self._send(400, xml_error("InvalidRequest", "Invalid copy source", 400))
            return
        source_bucket, source_key = source.split("/", 1)
        path = object_path(source_bucket, source_key)
        if not path.is_file():
            self._send(404, xml_error("NoSuchKey", "Source key not found", 404))
            return
        body = path.read_bytes()
        source_meta = self._meta(source_bucket, source_key)
        expected = self.headers.get("x-amz-copy-source-if-match")
        if expected and expected != source_meta.get("etag", etag(body)):
            self._send(412, xml_error("PreconditionFailed", "ETag mismatch", 412))
            return
        destination = object_path(bucket, key)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(body)
        self._store_meta(
            bucket, key, source_meta.get("content_type", "application/octet-stream"), body
        )
        payload = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            f"<CopyObjectResult><ETag>{etag(body)}</ETag>"
            f"<LastModified>{0}</LastModified></CopyObjectResult>"
        ).encode()
        self._send(200, payload, {"Content-Type": "application/xml"})

    # ---- DELETE ----
    def do_DELETE(self) -> None:  # noqa: N802
        bucket, key = self._split()
        if not key:
            self._send(400, xml_error("InvalidRequest", "Key required", 400))
            return
        path = object_path(bucket, key)
        if path.is_file():
            path.unlink()
            meta_file = meta_path(bucket, key)
            if meta_file.is_file():
                meta_file.unlink()
        self._send(204)

    def do_POST(self) -> None:  # noqa: N802
        # Presigned POST не используется; отвечаем явно, чтобы не висеть.
        self._send(405, xml_error("MethodNotAllowed", "POST is not supported", 405))


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(DATA_DIR / ".tmp", ignore_errors=True)
    port = int(os.environ.get("PORT", "9000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"s3 persistent server on :{port}, data={DATA_DIR}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
