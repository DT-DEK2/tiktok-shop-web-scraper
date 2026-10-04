"""The scrape CLI exposes the review/comment flags."""

from __future__ import annotations

import main as main_module


def test_scrape_accepts_no_reviews() -> None:
    args = main_module.build_parser().parse_args(["scrape", "--no-reviews"])

    assert args.no_reviews is True


def test_scrape_accepts_reviews_only() -> None:
    args = main_module.build_parser().parse_args(["scrape", "--reviews-only"])

    assert args.reviews_only is True


def test_scrape_accepts_reviews_max_pages() -> None:
    args = main_module.build_parser().parse_args(["scrape", "--reviews-max-pages", "7"])

    assert args.reviews_max_pages == 7
