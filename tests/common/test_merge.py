"""Offline tests for the raw merge level (roll by size / file count, upload)."""

from __future__ import annotations

import json

from typing import TYPE_CHECKING, Any

import pytest

from src.scraper.common.merge import (
    REVIEW_DATASET,
    MergeError,
    merge_and_upload,
    merge_raw_files,
    r2_key,
)
from src.scraper.common.storage import (
    merge_manifest_path,
    merge_part_path,
    raw_path,
    reviews_path,
    save_json_atomic,
)
from src.utils.r2 import R2Error
from tests.r2_fakes import FakeClient


if TYPE_CHECKING:
    from pathlib import Path


WEEK = "2026-09-28"


class _CountingClient(FakeClient):
    """FakeClient that records every uploaded key."""

    def __init__(self) -> None:
        super().__init__()
        self.puts: list[str] = []

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        self.puts.append(str(kwargs["Key"]))
        return super().put_object(**kwargs)


class _TruncatingClient(FakeClient):
    """FakeClient whose head_object always reports one byte less."""

    def head_object(self, Bucket: str, Key: str) -> dict[str, int]:  # noqa: N803
        response = super().head_object(Bucket=Bucket, Key=Key)
        response["ContentLength"] -= 1
        return response


def _raw(data_dir: Path, product_id: str, *, marker: str = "1") -> Path:
    path = raw_path(str(data_dir), product_id, WEEK)
    save_json_atomic(
        path,
        {
            "scrape_date": WEEK,
            "product_id": product_id,
            "url": f"https://shop.tiktok.com/view/product/{product_id}",
            "data": {"marker": marker},
        },
    )
    return path


def _part(data_dir: Path, part: int) -> dict[str, Any]:
    path = merge_part_path(str(data_dir), part, WEEK)
    return json.loads(path.read_text(encoding="utf-8"))


def _manifest(data_dir: Path) -> dict[str, Any]:
    return json.loads(
        merge_manifest_path(str(data_dir), WEEK).read_text(encoding="utf-8")
    )


def test_merge_rolls_by_file_count_and_keeps_the_last_part_open(
    tmp_path: Path,
) -> None:
    for product_id in ("1", "2", "3"):
        _raw(tmp_path, product_id)

    report = merge_raw_files(str(tmp_path), partition=WEEK, max_files=2)

    assert report.merged_files == ["1.json", "2.json", "3.json"]
    assert report.records_added == 3
    assert len(report.parts_written) == 2
    first, second = _part(tmp_path, 1), _part(tmp_path, 2)
    assert [record["product_id"] for record in first["records"]] == ["1", "2"]
    assert first["metadata"]["records"] == 2
    assert first["metadata"]["source_files"] == ["1.json", "2.json"]
    assert second["metadata"]["records"] == 1
    assert second["records"][0]["product_id"] == "3"
    manifest = _manifest(tmp_path)
    assert manifest["parts"][0]["closed"] is True
    assert manifest["parts"][1]["closed"] is False


def test_parts_are_compact_json(tmp_path: Path) -> None:
    _raw(tmp_path, "1")

    merge_raw_files(str(tmp_path), partition=WEEK)

    text = merge_part_path(str(tmp_path), 1, WEEK).read_text(encoding="utf-8")
    assert '": ' not in text
    assert '", "' not in text
    assert text.startswith('{"metadata":{"week":"2026-09-28"')


def test_open_part_continues_with_the_next_batch(tmp_path: Path) -> None:
    _raw(tmp_path, "1")
    merge_raw_files(str(tmp_path), partition=WEEK, max_files=2)

    _raw(tmp_path, "2")
    report = merge_raw_files(str(tmp_path), partition=WEEK, max_files=2)

    assert report.merged_files == ["2.json"]
    assert len(report.parts_written) == 1
    assert [record["product_id"] for record in _part(tmp_path, 1)["records"]] == [
        "1",
        "2",
    ]

    _raw(tmp_path, "3")
    merge_raw_files(str(tmp_path), partition=WEEK, max_files=2)

    assert [record["product_id"] for record in _part(tmp_path, 2)["records"]] == ["3"]
    assert _manifest(tmp_path)["parts"][0]["closed"] is True


def test_merged_files_are_not_merged_twice(tmp_path: Path) -> None:
    _raw(tmp_path, "1")
    merge_raw_files(str(tmp_path), partition=WEEK)

    report = merge_raw_files(str(tmp_path), partition=WEEK)

    assert report.merged_files == []
    assert report.parts_written == []
    assert len(_part(tmp_path, 1)["records"]) == 1


def test_merge_rolls_by_size(tmp_path: Path) -> None:
    _raw(tmp_path, "1")
    _raw(tmp_path, "2")

    report = merge_raw_files(str(tmp_path), partition=WEEK, max_size_bytes=1)

    assert len(report.parts_written) == 2
    assert _part(tmp_path, 1)["metadata"]["records"] == 1
    assert _part(tmp_path, 2)["metadata"]["records"] == 1


def test_changed_raw_file_is_merged_again(tmp_path: Path) -> None:
    _raw(tmp_path, "1", marker="1")
    merge_raw_files(str(tmp_path), partition=WEEK)

    _raw(tmp_path, "1", marker="second-version")
    report = merge_raw_files(str(tmp_path), partition=WEEK)

    assert report.merged_files == ["1.json"]
    records = _part(tmp_path, 1)["records"]
    assert [record["data"]["marker"] for record in records] == ["1", "second-version"]


def test_upload_publishes_the_product_detail_week_key(tmp_path: Path) -> None:
    _raw(tmp_path, "1")
    client = FakeClient()

    report = merge_and_upload(
        str(tmp_path), partition=WEEK, client=client, bucket="tiktok-raw"
    )

    key = r2_key(WEEK, "part-00001.json")
    assert key == f"product-detail/week={WEEK}/part-00001.json"
    assert report.parts_uploaded == [key]
    local = merge_part_path(str(tmp_path), 1, WEEK).read_bytes()
    assert client.objects[("tiktok-raw", key)] == local
    assert _manifest(tmp_path)["parts"][0]["uploaded_size"] == len(local)


def test_upload_sends_only_changed_parts(tmp_path: Path) -> None:
    _raw(tmp_path, "1")
    client = _CountingClient()
    merge_and_upload(str(tmp_path), partition=WEEK, client=client, bucket="tiktok-raw")
    assert len(client.puts) == 1

    merge_and_upload(str(tmp_path), partition=WEEK, client=client, bucket="tiktok-raw")
    assert len(client.puts) == 1

    _raw(tmp_path, "2")
    merge_and_upload(str(tmp_path), partition=WEEK, client=client, bucket="tiktok-raw")
    assert len(client.puts) == 2
    assert client.puts[0] == client.puts[1]


def test_upload_failure_is_retried_by_the_next_run(tmp_path: Path) -> None:
    _raw(tmp_path, "1")

    with pytest.raises(R2Error, match="remote"):
        merge_and_upload(
            str(tmp_path),
            partition=WEEK,
            client=_TruncatingClient(),
            bucket="tiktok-raw",
        )
    assert _manifest(tmp_path)["parts"][0]["uploaded_at"] is None

    report = merge_and_upload(
        str(tmp_path), partition=WEEK, client=FakeClient(), bucket="tiktok-raw"
    )
    assert report.parts_uploaded == [r2_key(WEEK, "part-00001.json")]


def test_missing_open_part_raises_a_merge_error(tmp_path: Path) -> None:
    _raw(tmp_path, "1")
    merge_raw_files(str(tmp_path), partition=WEEK)
    merge_part_path(str(tmp_path), 1, WEEK).unlink()
    _raw(tmp_path, "2")

    with pytest.raises(MergeError, match="open merge part"):
        merge_raw_files(str(tmp_path), partition=WEEK)


def test_review_dataset_uploads_to_the_product_review_prefix(tmp_path: Path) -> None:
    save_json_atomic(
        reviews_path(str(tmp_path), "111", WEEK),
        {
            "product_id": "111",
            "total_reviews": "2",
            "fetched_reviews": 2,
            "newest_review_time": 200,
            "reviews": [{"review_id": "r1"}, {"review_id": "r2"}],
        },
    )
    client = _CountingClient()

    report = merge_and_upload(
        str(tmp_path),
        partition=WEEK,
        client=client,
        bucket="tiktok-raw",
        dataset=REVIEW_DATASET,
    )

    assert client.puts == [r2_key(WEEK, "part-00001.json", "product-review")]
    key = f"product-review/week={WEEK}/part-00001.json"
    document = json.loads(client.objects[("tiktok-raw", key)])
    assert document["records"][0]["product_id"] == "111"
    assert document["metadata"]["source_files"] == ["111.json"]
    assert report.parts_uploaded == [key]
