"""Cloudflare R2 (S3-compatible) object download for task configs.

Task configs are data: they are published to the ``tiktok-silver`` bucket under
``configs/<task>/<name>.json`` and mirrored into the repository before a run
(ADR-009). ``Settings`` is imported lazily so tests and pure config parsing do
not configure loguru as a side effect.
"""

from __future__ import annotations

import os
import tempfile

from pathlib import Path
from typing import TYPE_CHECKING, Any

import boto3

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from loguru import logger


if TYPE_CHECKING:
    from src.settings import Settings


DEFAULT_BUCKET_SILVER = "tiktok-silver"
R2_TIMEOUT_SECONDS = 30
R2_MAX_ATTEMPTS = 2


class R2Error(RuntimeError):
    """R2 is unreachable or the requested object cannot be downloaded."""


def client_from_settings(source: Settings | None = None) -> Any:
    """Build a boto3 S3 client for R2 from ``Settings``.

    Args:
        source: settings to read; defaults to the global ``Settings``
            singleton, imported lazily to keep the module import side-effect
            free for tests.

    Raises:
        R2Error: a required ``R2_*`` key is empty.
    """
    if source is None:
        from src.settings import settings  # noqa: PLC0415

        source = settings
    missing = [
        name
        for name, value in (
            ("R2_ACCOUNT_ID", source.r2_account_id),
            ("R2_ACCESS_KEY_ID", source.r2_access_key_id),
            (
                "R2_SECRET_ACCESS_KEY",
                source.r2_secret_access_key.get_secret_value(),
            ),
        )
        if not value
    ]
    if missing:
        raise R2Error(f"missing {' / '.join(missing)} (see .env.example)")
    endpoint = f"https://{source.r2_account_id}.r2.cloudflarestorage.com"
    logger.debug(f"R2 client endpoint={endpoint} bucket={source.r2_bucket_silver}")
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=source.r2_access_key_id,
        aws_secret_access_key=source.r2_secret_access_key.get_secret_value(),
        region_name=source.r2_region,
        config=Config(
            connect_timeout=R2_TIMEOUT_SECONDS,
            read_timeout=R2_TIMEOUT_SECONDS,
            retries={"max_attempts": R2_MAX_ATTEMPTS},
        ),
    )


def fetch_object(*, bucket: str, key: str, dest: Path, client: Any) -> Path:
    """Download ``bucket/key`` to ``dest`` through a temp file + replace.

    ``client`` is explicit on purpose: production callers pass
    ``client_from_settings()``, tests pass a fake.
    """
    try:
        body: bytes = client.get_object(Bucket=bucket, Key=key)["Body"].read()
    except (BotoCoreError, ClientError) as error:
        raise R2Error(f"cannot read s3://{bucket}/{key}: {error}") from error
    if not body:
        raise R2Error(f"s3://{bucket}/{key} is empty")
    _write_atomic(dest, body)
    logger.info(f"[OK] fetched s3://{bucket}/{key} -> {dest} ({len(body)} bytes)")
    return dest


def upload_object(*, bucket: str, key: str, path: Path, client: Any) -> int:
    """Upload ``path`` to ``bucket/key`` as JSON; return the byte count."""
    data = path.read_bytes()
    try:
        client.put_object(
            Bucket=bucket, Key=key, Body=data, ContentType="application/json"
        )
    except (BotoCoreError, ClientError) as error:
        raise R2Error(f"cannot write s3://{bucket}/{key}: {error}") from error
    logger.info(f"[OK] uploaded {path} -> s3://{bucket}/{key} ({len(data)} bytes)")
    return len(data)


def object_size(*, bucket: str, key: str, client: Any) -> int:
    """Size in bytes of ``bucket/key`` on R2 (``head_object``)."""
    try:
        response = client.head_object(Bucket=bucket, Key=key)
    except (BotoCoreError, ClientError) as error:
        raise R2Error(f"cannot stat s3://{bucket}/{key}: {error}") from error
    return int(response["ContentLength"])


def _write_atomic(path: Path, data: bytes) -> None:
    """Write bytes through a temp file + replace so readers never see half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
        temp_path.replace(path)
    except OSError:
        temp_path.unlink(missing_ok=True)
        raise
