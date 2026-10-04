"""Run the PDP scraper over product ids and persist raw/html output."""

from __future__ import annotations

import random
import time

from dataclasses import dataclass
from typing import TYPE_CHECKING

import yaml

from loguru import logger

from src.scraper.common.storage import (
    html_path,
    raw_path,
    reviews_path,
    save_json_atomic,
    save_text_atomic,
    week_partition,
)
from src.scraper.product.parser import ProductParseError
from src.scraper.product.product import (
    CaptchaDetectedError,
    LoginRequiredError,
    ProductScraper,
)
from src.scraper.review.reviews import ReviewScraper, ReviewsBlockedError
from src.utils.browser.errors import ChromeError


if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from src.utils.browser.session import CDPBrowser


@dataclass
class ScrapeResult:
    """Outcome for one product id."""

    product_id: str
    ok: bool
    raw_path: Path | None = None
    error: str = ""
    blocked: bool = False
    reviews_path: Path | None = None
    reviews_count: int = 0
    review_error: str = ""


def load_product_ids(path: Path) -> list[str]:
    """Read product ids from a YAML list or a ``product_ids:`` mapping."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        raw = raw.get("product_ids", [])
    if not isinstance(raw, list):
        raise TypeError(f"{path}: expected a list or a 'product_ids' list")
    ids: list[str] = []
    for item in raw:
        value = str(item).strip()
        if value and value not in ids:
            ids.append(value)
    return ids


def run_scrape(
    product_ids: Sequence[str],
    *,
    browser: CDPBrowser,
    scraper: ProductScraper | None,
    data_dir: str,
    review_scraper: ReviewScraper | None = None,
    reviews_only: bool = False,
    max_retries: int = 3,
    delay_min: float = 0.5,
    delay_max: float = 2.0,
    rotate_every: int = 100,
    skip_existing: bool = True,
) -> list[ScrapeResult]:
    """Scrape each id with retries; stop the batch when a captcha appears.

    ``reviews_only`` skips the product fetch; when a review scraper is given it
    runs for every selected product, including products whose raw file was
    skipped (the review watermark keeps the rerun cheap).
    """
    partition = week_partition()
    results: list[ScrapeResult] = []
    for index, product_id in enumerate(product_ids, start=1):
        # Attached sessions keep the live browser's proxy: restarting would
        # only reconnect CDP, not rotate the IP (ADR-011).
        if (
            rotate_every > 0
            and not browser.attached
            and index > 1
            and (index - 1) % rotate_every == 0
        ):
            logger.info(f"[rotate] restarting browser/proxy after {index - 1} products")
            browser.close()
            browser.start()

        target = raw_path(data_dir, product_id, partition)
        if reviews_only:
            logger.info(f"[reviews-only] {product_id}: skipping the product fetch")
            result = ScrapeResult(
                product_id=product_id,
                ok=True,
                raw_path=target if target.exists() else None,
            )
        elif skip_existing and target.exists():
            logger.info(f"[skip] {product_id}: already scraped")
            result = ScrapeResult(product_id=product_id, ok=True, raw_path=target)
        else:
            result = _scrape_with_retries(
                product_id,
                scraper=scraper,
                data_dir=data_dir,
                partition=partition,
                max_retries=max_retries,
            )
        if result.ok and review_scraper is not None:
            result = _collect_reviews(
                product_id,
                review_scraper=review_scraper,
                data_dir=data_dir,
                partition=partition,
                result=result,
            )
        results.append(result)
        if result.blocked:
            logger.warning("[blocked] risk control; stopping the batch")
            break
        # Pacing: a burst of PDP requests deepens TikTok risk control.
        time.sleep(random.uniform(delay_min, delay_max))  # noqa: S311
    return results


def _collect_reviews(
    product_id: str,
    *,
    review_scraper: ReviewScraper,
    data_dir: str,
    partition: str,
    result: ScrapeResult,
) -> ScrapeResult:
    """Collect the product reviews; a block stops the batch, a failure is logged.

    The scraper owns the review file (it reads the previous watermark and
    merges the new comments in); the result only carries the path and counts.
    """
    try:
        bundle = review_scraper.scrape_all(product_id)
    except (CaptchaDetectedError, LoginRequiredError, ReviewsBlockedError) as exc:
        logger.warning(f"[reviews] {product_id}: blocked: {exc}")
        result.blocked = True
        result.review_error = str(exc)
        return result
    except (ProductParseError, ChromeError) as exc:
        logger.warning(f"[reviews] {product_id}: {exc}")
        result.review_error = str(exc)
        return result
    result.reviews_path = reviews_path(data_dir, product_id, partition)
    result.reviews_count = len(bundle.get("reviews") or [])
    logger.info(
        f"[reviews] {product_id}: {bundle.get('fetched_reviews', 0)} new, "
        f"{result.reviews_count} total -> {result.reviews_path}"
    )
    return result


def _scrape_with_retries(
    product_id: str,
    *,
    scraper: ProductScraper | None,
    data_dir: str,
    partition: str,
    max_retries: int,
) -> ScrapeResult:
    if scraper is None:
        return ScrapeResult(
            product_id=product_id, ok=False, error="no product scraper configured"
        )
    for attempt in range(1, max_retries + 1):
        try:
            record = scraper.scrape(product_id)
        except CaptchaDetectedError as exc:
            return ScrapeResult(
                product_id=product_id, ok=False, error=str(exc), blocked=True
            )
        except LoginRequiredError as exc:
            return ScrapeResult(
                product_id=product_id, ok=False, error=str(exc), blocked=True
            )
        except (ProductParseError, ChromeError) as exc:
            logger.warning(
                f"[retry] {product_id} attempt {attempt}/{max_retries}: {exc}"
            )
            if attempt >= max_retries:
                return ScrapeResult(product_id=product_id, ok=False, error=str(exc))
            continue

        raw_file = raw_path(data_dir, product_id, partition)
        save_json_atomic(
            raw_file,
            {
                "scrape_date": partition,
                "product_id": product_id,
                "url": record["url"],
                "data": record["data"],
            },
        )
        html = record.get("html")
        if isinstance(html, str) and html:
            save_text_atomic(html_path(data_dir, product_id, partition), html)
        logger.info(f"[OK] {product_id} -> {raw_file}")
        return ScrapeResult(product_id=product_id, ok=True, raw_path=raw_file)
    return ScrapeResult(product_id=product_id, ok=False, error="exhausted retries")
