"""Scrape every review/comment of one product through the page's own API.

The endpoint ``POST /api/shop/pdp_h5/get_product_reviews`` is verified live
(see ``docs/review-scraping.md``): same-origin, no signer, called with XHR
because the app patches ``window.fetch``. Reviews are always fetched from the
product PDP tab: the tab is navigated to the product once, a visible captcha is
solved (ADR-010), then pages are requested in the background.

Pagination is newest first (``sort_rule=2``) and the file keeps the newest
``review_time`` as a watermark: a rerun stops as soon as a page is entirely
older than the watermark, so only new comments are fetched.

TikTok gates the review API with a verification window (ADR-018): a solved
captcha allows about five requests, then the envelope answers ``code 10000``
(``100000`` is the hard ban). ``_renew_gate`` first tries to solve a fresh
captcha and, when none is offered (banned), rotates the proxy exit IP through
the ZingProxy change-ip URL and solves the challenge of the new IP. Exhausting
the renewal budget raises ``ReviewsBlockedError`` to stop the batch.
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
from src.utils.proxy.zingproxy import ZingProxyError, change_ip


if TYPE_CHECKING:
    from src.utils.browser.session import CDPBrowser


REVIEWS_API_PATH = "/api/shop/pdp_h5/get_product_reviews"
# Bundle enums (page.<hash>.js): sort 2 = MOST_RECENT, filter 1 = by star,
# value 6 = all stars (docs/review-scraping.md).
SORT_MOST_RECENT = 2
FILTER_STAR = 1
ALL_STARS = 6
# Envelope codes that ask for a verification: 10000 is the soft gate (a solved
# captcha opens a ~5-request window), 100000 the hard ban seen on a direct IP.
VERIFICATION_CODES = frozenset({10000, 100000})
# Pages inside a verification window are fetched back-to-back with a tiny
# jitter; pacing between products belongs to the batch runner.
FIRST_PAGE = 1
PAGE_DELAY_MIN_SECONDS = 0.2
PAGE_DELAY_MAX_SECONDS = 0.5

# `has_more=false` can arrive before the list is exhausted (observed after a
# gate renewal). It is trusted only when the stored count is close to the
# reported total; an empty answer ends the crawl after a second one.
TRUNCATION_RATIO = 0.98
TRUNCATION_MIN_GAP = 5
EMPTY_PAGE_LIMIT = 2
# Non-gate refusals (rare): exponential backoff, then block.
RETRY_MAX_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = 5.0
RETRY_BACKOFF_FACTOR = 3.0
# How long to wait for a challenge to appear (already visible / after a browser
# restart / after an IP rotation) and for a rotated exit IP to take effect.
GATE_WAIT_SECONDS = 5.0
RENEW_WAIT_SECONDS = 20.0
ROTATE_WAIT_SECONDS = 5.0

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
        page_size: int = 500,
        captcha_attempts: int = 3,
        max_pages: int = 0,
        page_timeout: int = 30,
        change_ip_url: str = "",
        gate_cycles: int = 30,
    ) -> None:
        self.browser = browser
        self.region = region
        self.locale = locale
        self.data_dir = data_dir
        self.partition = partition
        self.page_size = page_size
        self.captcha_attempts = captcha_attempts
        self.max_pages = max_pages
        self.page_timeout = page_timeout
        self.change_ip_url = change_ip_url
        self.gate_cycles = max(1, gate_cycles)
        self._captcha_solved = False

    # ------------------------------------------------------------------
    # Public flow
    # ------------------------------------------------------------------

    def scrape_all(self, product_id: str) -> dict[str, Any]:
        """Fetch the new reviews, merge them into the stored file and return it.

        A crawl interrupted by a block saves a partial bundle (``complete:
        false``, ``next_page``) so a rerun resumes from the gated page instead
        of walking the first pages again (ADR-019). A completed bundle refreshes
        from page 1 and stops at the stored watermark.
        """
        self._ensure_pdp(product_id)
        previous = self._load_previous(product_id)
        previous_reviews = previous.get("reviews")
        previous_reviews = (
            previous_reviews if isinstance(previous_reviews, list) else []
        )
        previous_complete = previous.get("complete", True) is not False
        watermark = _to_int(previous.get("newest_review_time"))
        page_start = self._resume_page(product_id, previous, previous_complete)

        collected: list[dict[str, Any]] = []
        seen: set[str] = {
            str(item.get("review_id"))
            for item in previous_reviews
            if isinstance(item, dict) and item.get("review_id")
        }
        total_reviews = previous.get("total_reviews")
        newest = watermark
        complete = False
        empty_pages = 0
        try:
            while True:
                payload = self._fetch_page(product_id, page_start)
                items = [
                    item
                    for item in _as_list(payload.get("product_reviews"))
                    if isinstance(item, dict)
                ]
                if payload.get("total_reviews") is not None:
                    total_reviews = payload.get("total_reviews")
                if items:
                    empty_pages = 0
                    _absorb_items(items, seen, collected, previous_complete, watermark)
                    page_newest = _newest_review_time(items)
                    if page_newest is not None and (
                        newest is None or page_newest > newest
                    ):
                        newest = page_newest
                else:
                    empty_pages += 1
                if previous_complete and _page_older_than(items, watermark):
                    logger.debug(
                        f"[reviews] {product_id}: watermark reached on page {page_start}"
                    )
                    complete = True
                    break
                # A premature `has_more=false` (seen after a gate renewal) must
                # not cut the crawl: keep walking while the stored count is
                # clearly below the reported total; two empty pages mean the
                # list is really exhausted.
                if empty_pages >= EMPTY_PAGE_LIMIT or (
                    not payload.get("has_more")
                    and not _looks_truncated(previous_reviews, collected, total_reviews)
                ):
                    complete = True
                    break
                if self.max_pages > 0 and page_start >= self.max_pages:
                    complete = False
                    break
                page_start += 1
                self._save_partial(
                    product_id,
                    previous_reviews,
                    collected,
                    total_reviews,
                    newest,
                    page_start,
                )
                _page_pause()
        except Exception:
            self._save_partial(
                product_id,
                previous_reviews,
                collected,
                total_reviews,
                newest,
                page_start,
            )
            raise

        bundle = self._save_bundle(
            product_id,
            previous_reviews,
            collected,
            total_reviews,
            newest,
            next_page=page_start + 1,
            complete=complete,
        )
        logger.info(
            f"[reviews] {product_id}: {len(collected)} new, "
            f"{len(bundle['reviews'])} stored (complete={complete})"
        )
        return bundle

    def _resume_page(
        self, product_id: str, previous: dict[str, Any], previous_complete: bool
    ) -> int:
        """Page to start at: 1 for a refresh, the saved cursor for a resume."""
        resume_page = _to_int(previous.get("next_page"))
        if previous_complete or resume_page is None or resume_page <= FIRST_PAGE:
            return FIRST_PAGE
        logger.info(f"[reviews] {product_id}: resuming at page {resume_page}")
        return resume_page

    def _save_partial(
        self,
        product_id: str,
        previous_reviews: list[Any],
        collected: list[dict[str, Any]],
        total_reviews: Any,
        newest: int | None,
        page_start: int,
    ) -> None:
        """Save a partial bundle so a rerun resumes from ``page_start``."""
        self._save_bundle(
            product_id,
            previous_reviews,
            collected,
            total_reviews,
            newest,
            next_page=page_start,
            complete=False,
        )

    def _save_bundle(
        self,
        product_id: str,
        previous_reviews: list[Any],
        collected: list[dict[str, Any]],
        total_reviews: Any,
        newest: int | None,
        *,
        next_page: int,
        complete: bool,
    ) -> dict[str, Any]:
        """Write the review bundle; partial writes keep the resume cursor."""
        bundle = {
            "product_id": product_id,
            "scraped_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "complete": complete,
            "next_page": next_page,
            "total_reviews": total_reviews,
            "fetched_reviews": len(collected),
            "newest_review_time": newest,
            "reviews": _merge_reviews(previous_reviews, collected),
        }
        path = reviews_path(
            self.data_dir, product_id, self.partition or week_partition()
        )
        save_json_atomic(path, bundle)
        return bundle

    # ------------------------------------------------------------------
    # PDP tab and captcha
    # ------------------------------------------------------------------

    def _ensure_pdp(self, product_id: str) -> None:
        """Keep the tab on the product PDP; reviews only work from that page."""
        if f"/view/product/{product_id}" in self._current_url():
            self._guard_captcha(product_id)
            return
        self._open_pdp(product_id)

    def _open_pdp(self, product_id: str) -> None:
        """Navigate the tab to the product PDP and wait until it is current."""
        url = build_product_url(product_id, region=self.region, locale=self.locale)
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
    # Verification gate (ADR-018)
    # ------------------------------------------------------------------

    def _renew_gate(self, product_id: str) -> bool:
        """Renew the review verification without restarting the browser.

        Measured 2026-10-04: clearing the shop cookies/cache/storage and
        reloading the PDP produces a fresh captcha (no logout wall) and a new
        window; a browser restart is only needed when the clear yields none.
        Restarts stay as a fallback so the profile churns as little as
        possible, and an IP rotation is the last resort (ban/exception).
        """
        if self._solve_captcha_if_visible(product_id, wait=GATE_WAIT_SECONDS):
            return True
        if self._clear_site_storage(product_id):
            self._open_pdp(product_id)
            if self._solve_captcha_if_visible(product_id, wait=RENEW_WAIT_SECONDS):
                return True
        if self._restart_browser(product_id):
            self._open_pdp(product_id)
            if self._solve_captcha_if_visible(product_id, wait=RENEW_WAIT_SECONDS):
                return True
        if not self.change_ip_url:
            logger.warning(
                f"[reviews] {product_id}: gate without a captcha and no "
                f"PROXY_CHANGE_IP_URL; cannot renew"
            )
            return False
        if not self._rotate_ip(product_id):
            return False
        self._open_pdp(product_id)
        return self._solve_captcha_if_visible(product_id, wait=RENEW_WAIT_SECONDS)

    def _wait_page_ready(self, timeout: float = 10.0) -> None:
        """Wait out a navigation so ``Runtime.evaluate`` has a live context."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                state = self.browser.run_js("document.readyState", timeout=5.0)
            except ChromeError:
                time.sleep(0.5)
                continue
            if state in ("interactive", "complete"):
                return
            time.sleep(0.3)

    def _clear_site_storage(self, product_id: str) -> bool:
        """Clear the shop cookies/cache/storage so TikTok issues a new captcha.

        The review profile carries no login, so dropping its cookies only
        invalidates the exhausted verification state (no logout wall).
        """
        try:
            self.browser.enable_network()
            self.browser.send_cdp("Network.clearBrowserCookies")
            self.browser.send_cdp("Network.clearBrowserCache")
            self.browser.send_cdp(
                "Storage.clearDataForOrigin",
                {"origin": "https://shop.tiktok.com", "storageTypes": "all"},
            )
        except ChromeError as exc:
            logger.warning(f"[reviews] {product_id}: storage clear failed: {exc}")
            return False
        self._captcha_solved = False
        logger.info(f"[reviews] {product_id}: cleared site storage for a new challenge")
        return True

    def _restart_browser(self, product_id: str) -> bool:
        """Restart the owned review browser; attached browsers cannot restart."""
        if getattr(self.browser, "attached", False):
            logger.warning(
                f"[reviews] {product_id}: attached browser cannot restart; "
                f"falling back to an IP rotation"
            )
            return False
        try:
            self.browser.close()
            self.browser.start()
        except ChromeError as exc:
            logger.warning(f"[reviews] {product_id}: browser restart failed: {exc}")
            return False
        self._captcha_solved = False
        logger.info(
            f"[reviews] {product_id}: restarted the browser for a new challenge"
        )
        return True

    def _solve_captcha_if_visible(self, product_id: str, *, wait: float) -> bool:
        """Wait for a captcha and solve it once; True when it was solved."""
        deadline = time.monotonic() + wait
        while True:
            if self.browser.query_selector(CAPTCHA_SELECTOR) is not None:
                if self._captcha_solved:
                    return False
                self._solve_captcha(product_id)
                self._captcha_solved = True
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.5)

    def _rotate_ip(self, product_id: str) -> bool:
        """Rotate the proxy exit IP through the live Chrome's change-ip URL."""
        try:
            result = change_ip(self.change_ip_url, live_port=self.browser.cdp_port)
        except ZingProxyError as exc:
            logger.warning(f"[reviews] {product_id}: change-ip failed: {exc}")
            return False
        message = str(result.get("message") or "").replace("\n", " ")[:80]
        logger.info(f"[reviews] {product_id}: rotated exit IP ({message or 'ok'})")
        time.sleep(ROTATE_WAIT_SECONDS)
        return True

    # ------------------------------------------------------------------
    # Review API
    # ------------------------------------------------------------------

    def _fetch_page(self, product_id: str, page_start: int) -> dict[str, Any]:
        """Fetch one page; verification gates renew, other refusals back off."""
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
        attempt = 0
        renewals = 0
        while True:
            self._guard_captcha(product_id)
            self._wait_page_ready()
            try:
                result = self.browser.run_js(
                    _FETCH_REVIEWS_JS,
                    REVIEWS_API_PATH,
                    body,
                    timeout=float(self.page_timeout),
                )
            except ChromeError as exc:
                # A captcha solve or storage clear can leave the page navigating;
                # the evaluate then loses its context. Treat it as retryable.
                attempt += 1
                reason = f"page context reset: {exc}"
                logger.warning(
                    f"[reviews] {product_id} page {page_start} "
                    f"attempt {attempt}/{RETRY_MAX_ATTEMPTS}: {reason}"
                )
                if attempt >= RETRY_MAX_ATTEMPTS:
                    raise ReviewsBlockedError(
                        f"reviews for {product_id} page {page_start}: {reason} "
                        f"after {attempt} attempt(s)"
                    ) from exc
                time.sleep(
                    RETRY_BACKOFF_SECONDS * (RETRY_BACKOFF_FACTOR ** (attempt - 1))
                )
                continue
            payload = self._payload_or_raise(product_id, result)
            code = payload.get("code")
            # A successful envelope carries no ``code`` field; only refusals do.
            if code not in (None, 0):
                if code in VERIFICATION_CODES:
                    renewals += 1
                    reason = f"code {code}"
                    logger.warning(
                        f"[reviews] {product_id} page {page_start}: {reason}; "
                        f"renewing verification ({renewals}/{self.gate_cycles})"
                    )
                    if renewals <= self.gate_cycles and self._renew_gate(product_id):
                        continue
                    raise ReviewsBlockedError(
                        f"reviews for {product_id} page {page_start}: {reason} "
                        f"after {renewals} renewal(s)"
                    )
                attempt += 1
                reason = f"code {code}"
                logger.warning(
                    f"[reviews] {product_id} page {page_start} "
                    f"attempt {attempt}/{RETRY_MAX_ATTEMPTS}: {reason}"
                )
                if attempt >= RETRY_MAX_ATTEMPTS:
                    raise ReviewsBlockedError(
                        f"reviews for {product_id} page {page_start}: {reason} "
                        f"after {attempt} attempt(s)"
                    )
                time.sleep(
                    RETRY_BACKOFF_SECONDS * (RETRY_BACKOFF_FACTOR ** (attempt - 1))
                )
                continue
            items = _as_list(payload.get("product_reviews"))
            throttled = (
                page_start == 1
                and not items
                and (_to_int(payload.get("total_reviews")) or 0) > 0
            )
            if not throttled:
                return payload
            attempt += 1
            reason = "empty first page with a non-zero total_reviews"
            logger.warning(
                f"[reviews] {product_id} page {page_start} "
                f"attempt {attempt}/{RETRY_MAX_ATTEMPTS}: {reason}"
            )
            if attempt >= RETRY_MAX_ATTEMPTS:
                raise ReviewsBlockedError(
                    f"reviews for {product_id} page {page_start}: {reason} "
                    f"after {attempt} attempt(s)"
                )
            time.sleep(RETRY_BACKOFF_SECONDS * (RETRY_BACKOFF_FACTOR ** (attempt - 1)))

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


def _absorb_items(
    items: list[dict[str, Any]],
    seen: set[str],
    collected: list[dict[str, Any]],
    previous_complete: bool,
    watermark: int | None,
) -> None:
    """Dedupe one page; a refresh run drops items older than the watermark."""
    for item in items:
        review_id = str(item.get("review_id") or "")
        if review_id and review_id in seen:
            continue
        # A resume run walks older pages on purpose, so no watermark filter.
        item_time = _review_time(item)
        if (
            previous_complete
            and watermark is not None
            and item_time is not None
            and item_time < watermark
        ):
            continue
        if review_id:
            seen.add(review_id)
        collected.append(item)


def _page_pause() -> None:
    time.sleep(random.uniform(PAGE_DELAY_MIN_SECONDS, PAGE_DELAY_MAX_SECONDS))  # noqa: S311


def _looks_truncated(
    previous_reviews: list[Any],
    collected: list[dict[str, Any]],
    total_reviews: Any,
) -> bool:
    """True when the stored reviews are clearly below the reported total."""
    total = _to_int(total_reviews)
    if total is None or total <= 0:
        return False
    stored = len(previous_reviews) + len(collected)
    return total - stored >= TRUNCATION_MIN_GAP and stored < total * TRUNCATION_RATIO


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
