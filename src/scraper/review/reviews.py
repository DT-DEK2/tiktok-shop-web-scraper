"""Scrape every review/comment of one product through the page's own API.

The endpoint ``POST /api/shop/pdp_h5/get_product_reviews`` is verified live
(see ``docs/review-scraping.md``): same-origin, no signer, called with XHR
because the app patches ``window.fetch``. Reviews are always fetched from the
product PDP tab: the tab is navigated to the product once, a visible captcha is
solved (ADR-010), then pages are requested in the background.

Pagination is newest first (``sort_rule=2``) and the file keeps the newest
``review_time`` as a watermark: a rerun stops as soon as a page is entirely
older than the watermark, so only new comments are fetched. A non-zero ``code``
(TikTok throttles with ``code: 100000``) is retried with exponential backoff and
then raises ``ReviewsBlockedError`` to stop the batch instead of burning the
session.
"""

from __future__ import annotations

import json
import random
import time

from datetime import UTC, datetime
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

from loguru import logger

from src.scraper.common.captcha import ensure_no_captcha
from src.scraper.common.storage import reviews_path, save_json_atomic, week_partition
from src.scraper.product.parser import ProductParseError
from src.scraper.product.product import (
    CAPTCHA_SELECTOR,
    CaptchaDetectedError,
    LoginRequiredError,
    build_product_url,
    is_login_wall,
)
from src.utils.browser.errors import ChromeError


if TYPE_CHECKING:
    from src.utils.browser.session import CDPBrowser


REVIEWS_API_PATH = "/api/shop/pdp_h5/get_product_reviews"
# Bundle enums (page.<hash>.js): sort 2 = MOST_RECENT, filter 1 = by star,
# value 6 = all stars (docs/review-scraping.md).
SORT_MOST_RECENT = 2
FILTER_STAR = 1
ALL_STARS = 6
RETRY_BACKOFF_FACTOR = 3.0

# ``run_js`` exposes positional args as ``arguments``; the page patches
# ``window.fetch`` (it hides the Response), so the request goes through
# XMLHttpRequest, same as ``_FETCH_PDP_JS`` in product.py.
_FETCH_REVIEWS_JS = """
const [apiPath, body] = arguments;
const response = await new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", apiPath);
    xhr.setRequestHeader("accept", "application/json,*/*;q=0.8");
    xhr.setRequestHeader("content-type", "application/json");
    xhr.withCredentials = true;
    xhr.onload = () => resolve({status: xhr.status, text: xhr.responseText});
    xhr.onerror = () => resolve({status: -1, text: ""});
    xhr.send(body);
});
let payload = null;
try { payload = JSON.parse(response.text); } catch (error) { payload = null; }
return {status: response.status, payload};
"""


class ReviewsBlockedError(Exception):
    """The review API keeps refusing (throttle); the batch must stop."""


class ReviewScraper:
    """Collect all reviews of one product, newest first."""

    def __init__(
        self,
        browser: CDPBrowser,
        *,
        region: str = "VN",
        locale: str = "en",
        data_dir: str = "data",
        partition: str | None = None,
        page_size: int = 100,
        delay_min: float = 1.0,
        delay_max: float = 3.0,
        captcha_attempts: int = 3,
        max_pages: int = 0,
        max_retries: int = 3,
        backoff_seconds: float = 5.0,
        page_timeout: int = 30,
    ) -> None:
        self.browser = browser
        self.region = region
        self.locale = locale
        self.data_dir = data_dir
        self.partition = partition
        self.page_size = page_size
        self.delay_min = delay_min
        self.delay_max = delay_max
        self.captcha_attempts = captcha_attempts
        self.max_pages = max_pages
        self.max_retries = max(1, max_retries)
        self.backoff_seconds = backoff_seconds
        self.page_timeout = page_timeout
        self._captcha_solved = False

    # ------------------------------------------------------------------
    # Public flow
    # ------------------------------------------------------------------

    def scrape_all(self, product_id: str) -> dict[str, Any]:
        """Fetch the new reviews, merge them into the stored file and return it."""
        self._ensure_pdp(product_id)
        previous = self._load_previous(product_id)
        watermark = _to_int(previous.get("newest_review_time"))
        previous_reviews = previous.get("reviews")
        previous_reviews = (
            previous_reviews if isinstance(previous_reviews, list) else []
        )

        collected: list[dict[str, Any]] = []
        seen: set[str] = {
            str(item.get("review_id"))
            for item in previous_reviews
            if isinstance(item, dict) and item.get("review_id")
        }
        total_reviews = previous.get("total_reviews")
        newest = watermark
        page_start = 1
        while True:
            payload = self._fetch_page(product_id, page_start)
            items = [
                item
                for item in _as_list(payload.get("product_reviews"))
                if isinstance(item, dict)
            ]
            for item in items:
                review_id = str(item.get("review_id") or "")
                if review_id and review_id in seen:
                    continue
                # Only items at or above the watermark are new; older ones were
                # stored by the previous run (the watermark is the stop point).
                item_time = _review_time(item)
                if (
                    watermark is not None
                    and item_time is not None
                    and item_time < watermark
                ):
                    continue
                if review_id:
                    seen.add(review_id)
                collected.append(item)
            if payload.get("total_reviews") is not None:
                total_reviews = payload.get("total_reviews")
            page_newest = _newest_review_time(items)
            if page_newest is not None and (newest is None or page_newest > newest):
                newest = page_newest

            if _page_older_than(items, watermark):
                logger.debug(
                    f"[reviews] {product_id}: watermark reached on page {page_start}"
                )
                break
            if not payload.get("has_more"):
                break
            if self.max_pages > 0 and page_start >= self.max_pages:
                break
            page_start += 1
            time.sleep(random.uniform(self.delay_min, self.delay_max))  # noqa: S311

        reviews = _merge_reviews(previous_reviews, collected)
        bundle = {
            "product_id": product_id,
            "scraped_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "total_reviews": total_reviews,
            "fetched_reviews": len(collected),
            "newest_review_time": newest,
            "reviews": reviews,
        }
        path = reviews_path(
            self.data_dir, product_id, self.partition or week_partition()
        )
        save_json_atomic(path, bundle)
        logger.info(
            f"[reviews] {product_id}: {len(collected)} new, {len(reviews)} stored -> {path}"
        )
        return bundle

    # ------------------------------------------------------------------
    # PDP tab and captcha
    # ------------------------------------------------------------------

    def _ensure_pdp(self, product_id: str) -> None:
        """Keep the tab on the product PDP; reviews only work from that page."""
        url = build_product_url(product_id, region=self.region, locale=self.locale)
        if f"/view/product/{product_id}" in self._current_url():
            self._guard_captcha(product_id)
            return
        logger.info(f"[reviews] {product_id}: opening the product PDP")
        self.browser.navigate(url, wait_load=False)
        self._captcha_solved = False
        deadline = time.monotonic() + self.page_timeout
        while time.monotonic() < deadline:
            current = self._current_url()
            if is_login_wall(current):
                raise LoginRequiredError(
                    f"reviews for {product_id}: TikTok redirected to the login wall "
                    f"({current[:120]}); use a proxy or a logged-in profile"
                )
            if f"/view/product/{product_id}" in current:
                self._guard_captcha(product_id)
                return
            time.sleep(0.5)
        raise ProductParseError(
            f"reviews for {product_id}: PDP did not open within {self.page_timeout}s"
        )

    def _guard_captcha(self, product_id: str) -> None:
        """Solve a visible captcha once per page; a second one stops the batch."""
        if self.browser.query_selector(CAPTCHA_SELECTOR) is None:
            return
        if self._captcha_solved:
            raise CaptchaDetectedError(
                f"captcha returned on reviews of {product_id} after a solve"
            )
        self._solve_captcha(product_id)
        self._captcha_solved = True

    def _solve_captcha(self, product_id: str) -> None:
        if self.captcha_attempts <= 0:
            raise CaptchaDetectedError(
                f"captcha on reviews of {product_id} (solver disabled)"
            )
        logger.warning(
            f"[captcha] reviews of {product_id}: detected, solving "
            f"(max {self.captcha_attempts} attempt(s))"
        )
        result = ensure_no_captcha(self.browser, max_attempts=self.captcha_attempts)
        if not result.get("solved") or not self._wait_captcha_gone():
            reason = result.get("reason", "solve failed")
            logger.warning(f"[captcha] reviews of {product_id}: solve failed: {result}")
            raise CaptchaDetectedError(f"captcha on reviews of {product_id}: {reason}")
        logger.info(
            f"[captcha] reviews of {product_id}: solved ({result.get('reason', 'ok')})"
        )

    def _wait_captcha_gone(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.browser.query_selector(CAPTCHA_SELECTOR) is None:
                return True
            time.sleep(0.5)
        return False

    # ------------------------------------------------------------------
    # Review API
    # ------------------------------------------------------------------

    def _fetch_page(self, product_id: str, page_start: int) -> dict[str, Any]:
        """Fetch one page; throttle/``code != 0`` gets a backoff, then blocks."""
        body = json.dumps(
            {
                "product_id": product_id,
                "page_start": page_start,
                "page_size": self.page_size,
                "sort_rule": SORT_MOST_RECENT,
                "review_filter": {
                    "filter_type": FILTER_STAR,
                    "filter_value": ALL_STARS,
                },
            }
        )
        reason = "unknown"
        for attempt in range(1, self.max_retries + 1):
            self._guard_captcha(product_id)
            result = self.browser.run_js(
                _FETCH_REVIEWS_JS,
                REVIEWS_API_PATH,
                body,
                timeout=float(self.page_timeout),
            )
            payload = self._payload_or_raise(product_id, result)
            code = payload.get("code")
            items = _as_list(payload.get("product_reviews"))
            throttled = (
                page_start == 1
                and not items
                and (_to_int(payload.get("total_reviews")) or 0) > 0
            )
            if code == 0 and not throttled:
                return payload
            reason = (
                f"code {code}"
                if code != 0
                else "empty first page with a non-zero total_reviews"
            )
            logger.warning(
                f"[reviews] {product_id} page {page_start} "
                f"attempt {attempt}/{self.max_retries}: {reason}"
            )
            if attempt < self.max_retries:
                time.sleep(
                    self.backoff_seconds * (RETRY_BACKOFF_FACTOR ** (attempt - 1))
                )
        raise ReviewsBlockedError(
            f"reviews for {product_id} page {page_start}: {reason} "
            f"after {self.max_retries} attempt(s)"
        )

    def _payload_or_raise(self, product_id: str, result: Any) -> dict[str, Any]:
        if not isinstance(result, dict):
            raise ProductParseError(f"review fetch for {product_id} returned no result")
        status = result.get("status")
        payload = result.get("payload")
        if status != HTTPStatus.OK or not isinstance(payload, dict):
            # A blocked fetch swaps the page for a captcha or the login wall.
            self._guard_captcha(product_id)
            current = self._current_url()
            if is_login_wall(current):
                raise LoginRequiredError(
                    f"reviews for {product_id}: TikTok redirected to the login wall "
                    f"({current[:120]}); use a proxy or a logged-in profile"
                )
            raise ReviewsBlockedError(f"reviews for {product_id}: HTTP {status}")
        return payload

    # ------------------------------------------------------------------
    # Storage helpers
    # ------------------------------------------------------------------

    def _load_previous(self, product_id: str) -> dict[str, Any]:
        path = reviews_path(
            self.data_dir, product_id, self.partition or week_partition()
        )
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return document if isinstance(document, dict) else {}

    def _current_url(self) -> str:
        try:
            value = self.browser.run_js("location.href", timeout=5.0)
            return str(value or "")
        except ChromeError:
            return ""


def _page_older_than(items: list[dict[str, Any]], watermark: int | None) -> bool:
    """True when every dated review on the page is older than the watermark."""
    if watermark is None:
        return False
    times = [value for item in items if (value := _review_time(item)) is not None]
    return bool(times) and max(times) < watermark


def _newest_review_time(items: list[dict[str, Any]]) -> int | None:
    times = [value for item in items if (value := _review_time(item)) is not None]
    return max(times) if times else None


def _review_time(item: dict[str, Any]) -> int | None:
    return _to_int(item.get("review_time"))


def _to_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _merge_reviews(
    previous: list[Any], fetched: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Merge old and new reviews, newest first, one entry per ``review_id``."""
    merged: dict[Any, dict[str, Any]] = {}
    for item in [*previous, *fetched]:
        if not isinstance(item, dict):
            continue
        key: Any = str(item.get("review_id") or "") or id(item)
        merged[key] = item
    return sorted(
        merged.values(), key=lambda item: _review_time(item) or 0, reverse=True
    )


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


__all__ = [
    "ALL_STARS",
    "FILTER_STAR",
    "REVIEWS_API_PATH",
    "SORT_MOST_RECENT",
    "ReviewScraper",
    "ReviewsBlockedError",
]
