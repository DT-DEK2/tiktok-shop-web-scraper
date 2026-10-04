"""Offline tests for the pipeline review integration."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from src.scraper.common.pipeline import run_scrape
from src.scraper.common.storage import (
    raw_path,
    reviews_path,
    save_json_atomic,
    week_partition,
)
from src.scraper.review.reviews import ReviewsBlockedError


if TYPE_CHECKING:
    from pathlib import Path


class FakeBrowser:
    """run_scrape only reads ``attached``; rotation stays off in these tests."""

    attached = True

    def close(self) -> None:
        raise AssertionError("the batch must not restart the browser")

    def start(self) -> None:
        raise AssertionError("the batch must not restart the browser")


class FakeProductScraper:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def url_for(self, product_id: str) -> str:
        return f"https://shop.tiktok.com/view/product/{product_id}"

    def scrape(self, product_id: str) -> dict[str, Any]:
        self.calls.append(product_id)
        return {
            "product_id": product_id,
            "url": f"https://shop.tiktok.com/view/product/{product_id}",
            "data": {"code": 0},
            "html": None,
        }


class FakeReviewScraper:
    def __init__(self, blocked_for: set[str] | None = None) -> None:
        self.calls: list[str] = []
        self.blocked_for = blocked_for or set()

    def scrape_all(self, product_id: str) -> dict[str, Any]:
        self.calls.append(product_id)
        if product_id in self.blocked_for:
            raise ReviewsBlockedError(f"blocked {product_id}")
        return {
            "product_id": product_id,
            "fetched_reviews": 1,
            "reviews": [{"review_id": "r1"}],
        }


def _run(
    tmp_path: Path,
    product_ids: list[str],
    *,
    product: FakeProductScraper | None = None,
    review: FakeReviewScraper | None = None,
    **kwargs: Any,
) -> list[Any]:
    return run_scrape(
        product_ids,
        browser=FakeBrowser(),  # type: ignore[arg-type]
        scraper=product,  # type: ignore[arg-type]
        data_dir=str(tmp_path),
        review_scraper=review,  # type: ignore[arg-type]
        delay_min=0.0,
        delay_max=0.0,
        **kwargs,
    )


def test_reviews_are_collected_after_the_product_fetch(tmp_path: Path) -> None:
    product = FakeProductScraper()
    review = FakeReviewScraper()

    results = _run(tmp_path, ["111"], product=product, review=review)

    assert results[0].ok is True
    assert results[0].reviews_count == 1
    assert results[0].reviews_path == reviews_path(
        str(tmp_path), "111", week_partition()
    )
    assert raw_path(str(tmp_path), "111", week_partition()).is_file()
    assert product.calls == ["111"]
    assert review.calls == ["111"]


def test_a_skipped_product_still_collects_reviews(tmp_path: Path) -> None:
    save_json_atomic(
        raw_path(str(tmp_path), "111", week_partition()),
        {"product_id": "111", "data": {"code": 0}},
    )
    product = FakeProductScraper()
    review = FakeReviewScraper()

    results = _run(tmp_path, ["111"], product=product, review=review)

    assert product.calls == []
    assert review.calls == ["111"]
    assert results[0].reviews_count == 1


def test_a_review_block_stops_the_batch(tmp_path: Path) -> None:
    review = FakeReviewScraper(blocked_for={"222"})

    results = _run(
        tmp_path,
        ["111", "222", "333"],
        product=FakeProductScraper(),
        review=review,
    )

    assert len(results) == 2
    assert results[-1].blocked is True
    assert results[-1].review_error
    assert review.calls == ["111", "222"]


def test_reviews_only_skips_the_product_fetch(tmp_path: Path) -> None:
    product = FakeProductScraper()
    review = FakeReviewScraper()

    results = _run(tmp_path, ["111"], product=product, review=review, reviews_only=True)

    assert product.calls == []
    assert review.calls == ["111"]
    assert results[0].raw_path is None
    assert results[0].reviews_count == 1


def test_no_review_scraper_leaves_the_result_unchanged(tmp_path: Path) -> None:
    results = _run(tmp_path, ["111"], product=FakeProductScraper(), review=None)

    assert results[0].reviews_path is None
    assert results[0].reviews_count == 0
