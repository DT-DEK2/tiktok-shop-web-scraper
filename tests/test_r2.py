"""Offline tests for the R2 upload/stat helpers."""

from __future__ import annotations

import pytest

from src.utils.r2 import R2Error, object_size, upload_object
from tests.r2_fakes import FakeClient


def test_upload_object_puts_the_bytes(tmp_path) -> None:
    path = tmp_path / "web_v1.json"
    path.write_bytes(b'[{"product_id": "173"}]')
    client = FakeClient()
    size = upload_object(bucket="b", key="k", path=path, client=client)
    assert size == len(path.read_bytes())
    assert client.objects[("b", "k")] == path.read_bytes()
    assert client.get_object(Bucket="b", Key="k")["Body"].read() == path.read_bytes()


def test_object_size_returns_the_stored_length() -> None:
    client = FakeClient({("b", "k"): b"12345"})
    assert object_size(bucket="b", key="k", client=client) == 5


def test_object_size_reports_a_missing_object() -> None:
    with pytest.raises(R2Error, match="cannot stat"):
        object_size(bucket="b", key="k", client=FakeClient())
