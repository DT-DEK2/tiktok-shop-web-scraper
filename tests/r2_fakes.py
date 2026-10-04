"""Shared fakes for the offline R2 tests (not collected by pytest)."""

from __future__ import annotations

from typing import Any

from botocore.exceptions import ClientError


class FakeBody:
    """Stand-in for the streaming body of a boto3 ``get_object`` response."""

    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return self._payload


class FakeClient:
    """Minimal S3 stand-in: objects keyed by ``(bucket, key)``."""

    def __init__(self, objects: dict[tuple[str, str], bytes] | None = None) -> None:
        self.objects = objects or {}

    def _missing(self, bucket: str, key: str) -> ClientError:
        return ClientError(
            {"Error": {"Code": "NoSuchKey", "Message": "missing"}}, "GetObject"
        )

    def get_object(self, Bucket: str, Key: str) -> dict[str, FakeBody]:  # noqa: N803
        try:
            payload = self.objects[(Bucket, Key)]
        except KeyError as error:
            raise self._missing(Bucket, Key) from error
        return {"Body": FakeBody(payload)}

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        self.objects[(kwargs["Bucket"], kwargs["Key"])] = kwargs["Body"]
        return {}

    def head_object(self, Bucket: str, Key: str) -> dict[str, int]:  # noqa: N803
        try:
            payload = self.objects[(Bucket, Key)]
        except KeyError as error:
            raise self._missing(Bucket, Key) from error
        return {"ContentLength": len(payload)}
