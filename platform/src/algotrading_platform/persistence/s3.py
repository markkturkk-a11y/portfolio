"""Thin boto3 wrapper. Uses standard AWS env vars / instance profile / ~/.aws/credentials."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import IO
from urllib.parse import urlparse


@dataclass(frozen=True)
class S3Uri:
    bucket: str
    key: str

    @classmethod
    def parse(cls, uri: str) -> S3Uri:
        if not uri.startswith("s3://"):
            raise ValueError(f"not an s3 URI: {uri}")
        p = urlparse(uri)
        return cls(bucket=p.netloc, key=p.path.lstrip("/"))

    def __str__(self) -> str:
        return f"s3://{self.bucket}/{self.key}"


class S3Client:
    """Lazy boto3 client. Don't import boto3 at module load — keeps research-only env light."""

    def __init__(self, *, endpoint_url: str | None = None, region: str | None = None):
        self._endpoint_url = endpoint_url or os.environ.get("ALGOPLAT_S3_ENDPOINT")
        self._region = region or os.environ.get("AWS_REGION", "us-east-1")
        self._client = None

    def _get(self):
        if self._client is None:
            import boto3  # local import: optional in research-only setups

            self._client = boto3.client(
                "s3",
                endpoint_url=self._endpoint_url,
                region_name=self._region,
            )
        return self._client

    def download_file(self, uri: str, dest: Path) -> Path:
        u = S3Uri.parse(uri)
        dest.parent.mkdir(parents=True, exist_ok=True)
        self._get().download_file(u.bucket, u.key, str(dest))
        return dest

    def upload_file(self, src: Path, uri: str, *, content_type: str | None = None) -> str:
        u = S3Uri.parse(uri)
        extra = {"ContentType": content_type} if content_type else None
        self._get().upload_file(str(src), u.bucket, u.key, ExtraArgs=extra)
        return uri

    def upload_fileobj(self, fileobj: IO[bytes], uri: str, *, content_type: str | None = None) -> str:
        u = S3Uri.parse(uri)
        extra = {"ContentType": content_type} if content_type else None
        self._get().upload_fileobj(fileobj, u.bucket, u.key, ExtraArgs=extra)
        return uri

    def head(self, uri: str) -> dict | None:
        u = S3Uri.parse(uri)
        try:
            return self._get().head_object(Bucket=u.bucket, Key=u.key)
        except Exception:
            return None

    def list_keys(self, uri_prefix: str) -> list[str]:
        u = S3Uri.parse(uri_prefix)
        paginator = self._get().get_paginator("list_objects_v2")
        keys: list[str] = []
        for page in paginator.paginate(Bucket=u.bucket, Prefix=u.key):
            for obj in page.get("Contents", []):
                keys.append(f"s3://{u.bucket}/{obj['Key']}")
        return keys


def sha256_file(path: Path, *, chunk: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()
