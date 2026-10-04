"""Run the PDP scraper over product ids and persist raw/html output.

Every processed product leaves exactly one raw record in
``data/raw/product/<week>/<pid>.json`` (``docs/decisions/ADR-016-status-records.md``):
``status: ok`` with the payload, or a terminal status (``deleted``,
``not_available_region``, ``unavailable``, ``failed``) without one. A terminal
record is not retried by the next run; ``failed`` is. Risk-control blocks write
no record and stop the batch, so a rerun fills the gap.
"""

from __future__ import annotations

import json
import random
import time

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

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
from src.scraper.product.parser import (
    STATUS_DELETED,
    STATUS_NOT_AVAILABLE_REGION,
    STATUS_OK,
    STATUS_UNAVAILABLE,
    ProductParseError,
    ProductUnavailableError,
)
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


STATUS_FAILED = "failed"
STATUS_BLOCKED = "blocked"
# A raw record with one of these is done; anything else means "run again".
TERMINAL_STATUSES = frozenset(
    {STATUS_OK, STATUS_DELETED, STATUS_NOT_AVAILABLE_REGION, STATUS_UNAVAILABLE}
)


@dataclass
class ScrapeResult:
    """Outcome for one product id."""

    product_id: str
    ok: bool
    raw_path: Path | None = None
    error: str = ""
    blocked: bool = False
    status: str = ""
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
        previous = _raw_status(target)
        fetched = True
        if reviews_only:
            logger.info(f"[reviews-only] {product_id}: skipping the product fetch")
            result = ScrapeResult(
                product_id=product_id,
                ok=True,
                raw_path=target if target.exists() else None,
                status=previous or "",
            )
        elif skip_existing and previous in TERMINAL_STATUSES:
            logger.info(f"[skip] {product_id}: already scraped ({previous})")
            fetched = False
            result = ScrapeResult(
                product_id=product_id,
                ok=previous == STATUS_OK,
                raw_path=target,
                status=previous,
            )
        else:
            if previous is not None:
                logger.info(f"[retry] {product_id}: previous status '{previous}'")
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
        # Pacing only between real requests: a batch that skips thousands of
        # terminal records must not pay the inter-product delay.
        if fetched:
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
            product_id=product_id,
            ok=False,
            status=STATUS_FAILED,
            error="no product scraper configured",
        )
    url = scraper.url_for(product_id)
    for attempt in range(1, max_retries + 1):
        try:
            record = scraper.scrape(product_id)
        except ProductUnavailableError as exc:
            raw_file = _write_status_record(
                data_dir,
                product_id,
                partition,
                url,
                status=exc.status,
                error=str(exc),
                error_code=exc.error_code,
                error_message=exc.error_message,
            )
            logger.warning(f"[{exc.status}] {product_id}: {exc}")
            return ScrapeResult(
                product_id=product_id,
                ok=False,
                raw_path=raw_file,
                status=exc.status,
                error=str(exc),
            )
        except (CaptchaDetectedError, LoginRequiredError) as exc:
            return ScrapeResult(
                product_id=product_id,
                ok=False,
                status=STATUS_BLOCKED,
                error=str(exc),
                blocked=True,
            )
        except (ProductParseError, ChromeError) as exc:
            logger.warning(
                f"[retry] {product_id} attempt {attempt}/{max_retries}: {exc}"
            )
            if attempt >= max_retries:
                raw_file = _write_status_record(
                    data_dir,
                    product_id,
                    partition,
                    url,
                    status=STATUS_FAILED,
                    error=str(exc),
                )
                return ScrapeResult(
                    product_id=product_id,
                    ok=False,
                    raw_path=raw_file,
                    status=STATUS_FAILED,
                    error=str(exc),
                )
            continue

        raw_file = raw_path(data_dir, product_id, partition)
        save_json_atomic(
            raw_file,
            {
                "scrape_date": partition,
                "product_id": product_id,
                "url": record["url"],
                "status": STATUS_OK,
                "checked_at": _now(),
                "data": record["data"],
            },
        )
        html = record.get("html")
        if isinstance(html, str) and html:
            save_text_atomic(html_path(data_dir, product_id, partition), html)
        logger.info(f"[OK] {product_id} -> {raw_file}")
        return ScrapeResult(
            product_id=product_id,
            ok=True,
            raw_path=raw_file,
            status=STATUS_OK,
        )
    return ScrapeResult(
        product_id=product_id,
        ok=False,
        status=STATUS_FAILED,
        error="exhausted retries",
    )


def _write_status_record(
    data_dir: str,
    product_id: str,
    partition: str,
    url: str,
    *,
    status: str,
    error: str = "",
    error_code: Any | None = None,
    error_message: str = "",
) -> Path:
    """Write the terminal-status raw record of a product without a payload."""
    raw_file = raw_path(data_dir, product_id, partition)
    record: dict[str, Any] = {
        "scrape_date": partition,
        "product_id": product_id,
        "url": url,
        "status": status,
        "checked_at": _now(),
    }
    if error_code is not None:
        record["error_code"] = error_code
    if error_message:
        record["error_message"] = error_message
    if error:
        record["error"] = error
    save_json_atomic(raw_file, record)
    return raw_file


def _raw_status(path: Path) -> str | None:
    """Status of an existing raw record; legacy files without one count as ok."""
    if not path.is_file():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(document, dict):
        return None
    status = document.get("status")
    if not isinstance(status, str) or not status:
        return STATUS_OK
    return status


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
