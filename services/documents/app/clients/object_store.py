import asyncio
import hashlib
from typing import Protocol

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from app.domain.errors import Problem

BUCKET = "docs"
MAX_SIZE = 52_428_800
URL_TTL = 900


class ObjectStore(Protocol):
    async def ensure_bucket(self) -> None: ...
    async def check_ready(self) -> None: ...
    async def presign(self, key: str, mime: str, size: int) -> str: ...
    async def verify_and_copy(
        self, key: str, destination: str, mime: str, size: int, expected_sha: str | None
    ) -> str: ...


class S3ObjectStore:
    def __init__(self, settings):
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url,
            region_name=settings.s3_region,
            aws_access_key_id=settings.s3_access_key,
            aws_secret_access_key=settings.s3_secret_key,
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                connect_timeout=3,
                read_timeout=30,
                retries={"max_attempts": 3},
            ),
        )
        self.region = settings.s3_region

    async def ensure_bucket(self):
        def ensure():
            try:
                self.client.head_bucket(Bucket=BUCKET)
            except ClientError as exc:
                if str(exc.response["Error"]["Code"]) not in {"404", "NoSuchBucket"}:
                    raise
                args = {"Bucket": BUCKET}
                if self.region != "us-east-1":
                    args["CreateBucketConfiguration"] = {"LocationConstraint": self.region}
                try:
                    self.client.create_bucket(**args)
                except ClientError as create_error:
                    if create_error.response["Error"]["Code"] != "BucketAlreadyOwnedByYou":
                        raise

        await asyncio.to_thread(ensure)

    async def check_ready(self):
        await asyncio.to_thread(self.client.head_bucket, Bucket=BUCKET)

    async def presign(self, key, mime, size):
        return await asyncio.to_thread(
            self.client.generate_presigned_url,
            "put_object",
            Params={"Bucket": BUCKET, "Key": key, "ContentType": mime, "ContentLength": size},
            ExpiresIn=URL_TTL,
            HttpMethod="PUT",
        )

    async def verify_and_copy(self, key, destination, mime, size, expected_sha):
        # Copy first: verification reads the immutable, server-owned destination,
        # preventing an overwrite of the presigned upload between hashing and copying.
        def verify():
            try:
                head = self.client.head_object(Bucket=BUCKET, Key=key)
                if head["ContentLength"] != size or head.get("ContentType") != mime:
                    raise Problem(422, "UPLOAD_MISMATCH")
                self.client.copy_object(
                    Bucket=BUCKET,
                    Key=destination,
                    CopySource={"Bucket": BUCKET, "Key": key},
                    CopySourceIfMatch=head["ETag"],
                )
                response = self.client.get_object(Bucket=BUCKET, Key=destination)
                body = response["Body"]
                digest, total = hashlib.sha256(), 0
                try:
                    while block := body.read(1024 * 1024):
                        total += len(block)
                        if total > MAX_SIZE:
                            raise Problem(413, "UPLOAD_TOO_LARGE")
                        digest.update(block)
                finally:
                    body.close()
                sha = digest.hexdigest()
                if (
                    total != size
                    or response.get("ContentType") != mime
                    or (expected_sha and sha != expected_sha)
                ):
                    raise Problem(422, "UPLOAD_MISMATCH")
                return sha
            except ClientError as exc:
                code = str(exc.response["Error"]["Code"])
                if code in {"404", "NoSuchKey", "NotFound"}:
                    raise Problem(422, "UPLOAD_NOT_FOUND") from exc
                if code in {"412", "PreconditionFailed"}:
                    raise Problem(409, "UPLOAD_CHANGED") from exc
                raise

        return await asyncio.to_thread(verify)
