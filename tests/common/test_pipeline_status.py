"""Offline tests for the per-product status records in data/raw/product/."""

from __future__ import annotations

import json

from typing import TYPE_CHECKING, Any

from src.scraper.common.pipeline import run_scrape
from src.scraper.common.storage import raw_path, save_json_atomic, week_partition
from src.scraper.product.parser import (
    STATUS_DELETED,
    ProductParseError,
    ProductUnavailableError,
)
from src.scraper.product.product import CaptchaDetectedError


if TYPE_CHECKING:
    from pathlib import Path


STATUS_FAILED = "failed"


class FakeBrowser:
    attached = True

    def close(self) -> None:
        raise AssertionError("the batch must not restart the browser")

    def start(self) -> None:
        raise AssertionError("the batch must not restart the browser")


class FakeProductScraper:
    """Replays a per-id action: ok, deleted, failed or blocked."""

    def __init__(self, behavior: dict[str, str] | None = None) -> None:
        self.behavior = behavior or {}
        self.calls: list[str] = []

    def url_for(self, product_id: str) -> str:
        return f"https://shop.tiktok.com/view/product/{product_id}"

    def scrape(self, product_id: str) -> dict[str, Any]:
        self.calls.append(product_id)
        action = self.behavior.get(product_id, "ok")
        if action == "deleted":
            raise ProductUnavailableError(
                product_id, 23002002, "get product detail not exist"
            )
        if action == "failed":
            raise ProductParseError(f"{product_id}: boom")
        if action == "blocked":
            raise CaptchaDetectedError(f"captcha on {product_id}")
        return {
            "product_id": product_id,
            "url": self.url_for(product_id),
            "data": {"code": 0},
            "html": None,
        }


def _run(
    tmp_path: Path,
    product_ids: list[str],
    scraper: FakeProductScraper,
) -> list[Any]:
    return run_scrape(
        product_ids,
        browser=FakeBrowser(),  # type: ignore[arg-type]
        scraper=scraper,  # type: ignore[arg-type]
        data_dir=str(tmp_path),
        max_retries=1,
        delay_min=0.0,
        delay_max=0.0,
    )


def _record(tmp_path: Path, product_id: str) -> dict[str, Any]:
    path = raw_path(str(tmp_path), product_id, week_partition())
    assert path.is_file()
    return json.loads(path.read_text(encoding="utf-8"))


def test_ok_writes_a_status_ok_record(tmp_path: Path) -> None:
    scraper = FakeProductScraper()

    results = _run(tmp_path, ["111"], scraper)

    record = _record(tmp_path, "111")
    assert record["status"] == "ok"
    assert record["data"] == {"code": 0}
    assert record["checked_at"]
    assert results[0].ok is True
    assert results[0].status == "ok"


def test_unavailable_writes_a_terminal_record_and_continues(tmp_path: Path) -> None:
    scraper = FakeProductScraper({"111": "deleted"})

    results = _run(tmp_path, ["111", "222"], scraper)

    record = _record(tmp_path, "111")
    assert record["status"] == STATUS_DELETED
    assert record["error_code"] == 23002002
    assert record["error_message"] == "get product detail not exist"
    assert "data" not in record
    assert scraper.calls == ["111", "222"]
    assert results[0].status == STATUS_DELETED and results[0].ok is False
    assert results[1].status == "ok"


def test_failed_writes_a_record_and_is_retried_next_run(tmp_path: Path) -> None:
    failed = FakeProductScraper({"111": "failed"})

    first = _run(tmp_path, ["111"], failed)
    assert first[0].status == STATUS_FAILED
    assert _record(tmp_path, "111")["status"] == STATUS_FAILED

    retry = FakeProductScraper()
    second = _run(tmp_path, ["111"], retry)

    assert retry.calls == ["111"]
    assert second[0].status == "ok"
    assert _record(tmp_path, "111")["status"] == "ok"


def test_terminal_records_are_skipped_next_run(tmp_path: Path) -> None:
    save_json_atomic(
        raw_path(str(tmp_path), "111", week_partition()),
        {
            "product_id": "111",
            "status": STATUS_DELETED,
            "error_code": 23002002,
            "error_message": "get product detail not exist",
        },
    )
    scraper = FakeProductScraper()

    results = _run(tmp_path, ["111"], scraper)

    assert scraper.calls == []
    assert results[0].status == STATUS_DELETED


def test_legacy_records_without_status_count_as_done(tmp_path: Path) -> None:
    save_json_atomic(
        raw_path(str(tmp_path), "111", week_partition()),
        {"product_id": "111", "data": {"code": 0}},
    )
    scraper = FakeProductScraper()

    results = _run(tmp_path, ["111"], scraper)

    assert scraper.calls == []
    assert results[0].ok is True
    assert results[0].status == "ok"


def test_blocked_writes_no_record_and_stops_the_batch(tmp_path: Path) -> None:
    scraper = FakeProductScraper({"111": "blocked"})

    results = _run(tmp_path, ["111", "222"], scraper)

    assert len(results) == 1
    assert results[0].blocked is True
    assert scraper.calls == ["111"]
    assert not raw_path(str(tmp_path), "111", week_partition()).exists()
