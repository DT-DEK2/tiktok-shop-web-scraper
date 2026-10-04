"""Offline tests for the review scraper (pdp_h5/get_product_reviews)."""

from __future__ import annotations

import json

from typing import TYPE_CHECKING, Any

import pytest

from src.scraper.common.storage import reviews_path, save_json_atomic
from src.scraper.product.product import CaptchaDetectedError, build_product_url
from src.scraper.review.reviews import (
    REVIEWS_API_PATH,
    ReviewScraper,
    ReviewsBlockedError,
)
from src.utils.browser.errors import ChromeError


if TYPE_CHECKING:
    from pathlib import Path


WEEK = "2026-09-28"


@pytest.fixture(autouse=True)
def _no_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    """Zero every module-level pause so the suite stays fast."""
    for name in (
        "PAGE_DELAY_MIN_SECONDS",
        "PAGE_DELAY_MAX_SECONDS",
        "GATE_WAIT_SECONDS",
        "RENEW_WAIT_SECONDS",
        "ROTATE_WAIT_SECONDS",
        "RETRY_BACKOFF_SECONDS",
    ):
        monkeypatch.setattr(f"src.scraper.review.reviews.{name}", 0.0)


class FakeBrowser:
    """Duck-typed CDPBrowser: queued API pages, a captcha flag, navigation log."""

    attached = False
    cdp_port = 0

    def __init__(
        self,
        *,
        current_url: str = "https://shop.tiktok.com/vn?local=en",
        pages: list[dict[str, Any]] | None = None,
        captcha: bool = False,
        challenge_on_restart: bool = False,
        challenge_on_clear: bool = False,
        js_errors: int = 0,
    ) -> None:
        self.current_url = current_url
        self.pages = list(pages or [])
        self.captcha = captcha
        self.challenge_on_restart = challenge_on_restart
        self.challenge_on_clear = challenge_on_clear
        self.js_errors = js_errors
        self.restarts = 0
        self.cdp_calls: list[tuple[str, Any]] = []
        self.navigations: list[str] = []
        self.js_calls: list[tuple[str, tuple[Any, ...]]] = []

    def close(self) -> None:
        pass

    def start(self) -> None:
        self.restarts += 1
        if self.challenge_on_restart:
            self.captcha = True

    def send_cdp(
        self, method: str, params: Any | None = None, *, timeout: float = 30.0
    ) -> dict[str, Any]:
        self.cdp_calls.append((method, params))
        if method == "Network.clearBrowserCookies" and self.challenge_on_clear:
            self.captcha = True
        return {}

    def enable_network(self) -> None:
        pass

    def run_js(self, expression: str, *args: Any, timeout: float = 30.0) -> Any:
        self.js_calls.append((expression, args))
        if self.js_errors > 0:
            self.js_errors -= 1
            raise ChromeError("Inspected target navigated or closed")
        if expression == "location.href":
            return self.current_url
        if expression == "document.readyState":
            return "complete"
        if self.pages:
            return self.pages.pop(0)
        raise AssertionError("no queued review page")

    def query_selector(self, selector: str) -> object | None:
        if self.captcha and selector == "#captcha-verify-image":
            return object()
        return None

    def navigate(self, url: str, *, wait_load: bool = True) -> None:
        self.navigations.append(url)
        self.current_url = url

    def review_calls(self) -> list[tuple[Any, ...]]:
        return [
            args
            for expression, args in self.js_calls
            if args and args[0] == REVIEWS_API_PATH
        ]


def review(review_id: str, review_time: int) -> dict[str, Any]:
    return {
        "review_id": review_id,
        "review_time": str(review_time),
        "review_text": f"text {review_id}",
    }


def api_page(
    items: list[dict[str, Any]],
    *,
    has_more: bool = True,
    total: str = "10",
    code: int = 0,
) -> dict[str, Any]:
    return {
        "status": 200,
        "payload": {
            "code": code,
            "product_reviews": items,
            "has_more": has_more,
            "total_reviews": total,
        },
    }


def _scraper(browser: FakeBrowser, tmp_path: Path) -> ReviewScraper:
    return ReviewScraper(
        browser,  # type: ignore[arg-type]
        data_dir=str(tmp_path),
        partition=WEEK,
        page_timeout=5,
    )


def test_pages_are_fetched_newest_first_and_deduped(tmp_path: Path) -> None:
    browser = FakeBrowser(
        current_url=build_product_url("111"),
        pages=[
            api_page([review("a", 300), review("b", 200)], total="3"),
            api_page([review("b", 200), review("c", 100)], has_more=False, total="3"),
        ],
    )
    scraper = _scraper(browser, tmp_path)

    bundle = scraper.scrape_all("111")

    assert [item["review_id"] for item in bundle["reviews"]] == ["a", "b", "c"]
    assert bundle["fetched_reviews"] == 3
    assert bundle["newest_review_time"] == 300
    assert bundle["complete"] is True
    assert bundle["next_page"] == 3
    stored = json.loads(
        reviews_path(str(tmp_path), "111", WEEK).read_text(encoding="utf-8")
    )
    assert stored == bundle
    body = json.loads(browser.review_calls()[0][1])
    assert body["page_size"] == 500
    assert body["sort_rule"] == 2
    assert body["review_filter"] == {"filter_type": 1, "filter_value": 6}


def test_rerun_stops_at_the_time_watermark(tmp_path: Path) -> None:
    previous = {
        "product_id": "111",
        "total_reviews": "9",
        "newest_review_time": 200,
        "reviews": [review("old", 200)],
    }
    save_json_atomic(reviews_path(str(tmp_path), "111", WEEK), previous)
    browser = FakeBrowser(
        current_url=build_product_url("111"),
        pages=[
            api_page([review("new1", 300)]),
            api_page([review("old2", 150)]),
            api_page([review("old3", 100)], has_more=False),
        ],
    )
    scraper = _scraper(browser, tmp_path)

    bundle = scraper.scrape_all("111")

    assert len(browser.review_calls()) == 2  # page 3 is never requested
    assert bundle["fetched_reviews"] == 1
    assert [item["review_id"] for item in bundle["reviews"]] == ["new1", "old"]
    assert bundle["newest_review_time"] == 300
    assert bundle["complete"] is True
    assert bundle["next_page"] == 3


def test_hard_ban_blocks_without_a_renewal(tmp_path: Path) -> None:
    browser = FakeBrowser(
        current_url=build_product_url("111"),
        pages=[api_page([], code=100000) for _ in range(3)],
    )
    scraper = _scraper(browser, tmp_path)

    with pytest.raises(ReviewsBlockedError, match="after 1 renewal"):
        scraper.scrape_all("111")

    assert len(browser.review_calls()) == 1  # no captcha, no change-ip URL


def test_gate_recovers_when_the_renewal_succeeds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    browser = FakeBrowser(
        current_url=build_product_url("111"),
        pages=[
            api_page([], code=10000),
            api_page([review("a", 1)], has_more=False, total="1"),
        ],
    )
    scraper = _scraper(browser, tmp_path)
    monkeypatch.setattr(ReviewScraper, "_renew_gate", lambda self, product_id: True)

    bundle = scraper.scrape_all("111")

    assert bundle["fetched_reviews"] == 1
    assert len(browser.review_calls()) == 2


def test_gate_cycle_cap_blocks(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    browser = FakeBrowser(
        current_url=build_product_url("111"),
        pages=[api_page([], code=10000) for _ in range(5)],
    )
    scraper = ReviewScraper(
        browser,  # type: ignore[arg-type]
        data_dir=str(tmp_path),
        partition=WEEK,
        page_timeout=5,
        gate_cycles=2,
    )
    monkeypatch.setattr(ReviewScraper, "_renew_gate", lambda self, product_id: True)

    with pytest.raises(ReviewsBlockedError, match="after 3 renewal"):
        scraper.scrape_all("111")

    assert len(browser.review_calls()) == 3  # two renewals, then the cap


def test_empty_first_page_with_a_total_is_treated_as_a_throttle(tmp_path: Path) -> None:
    browser = FakeBrowser(
        current_url=build_product_url("111"),
        pages=[
            api_page([], has_more=False, total="5"),
            api_page([review("a", 1)], has_more=False, total="1"),
        ],
    )
    scraper = _scraper(browser, tmp_path)

    bundle = scraper.scrape_all("111")

    assert bundle["fetched_reviews"] == 1
    assert len(browser.review_calls()) == 2


def test_an_unsolved_captcha_stops_the_batch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    browser = FakeBrowser(
        current_url="https://shop.tiktok.com/vn?local=en", captcha=True
    )
    scraper = _scraper(browser, tmp_path)
    monkeypatch.setattr(
        "src.scraper.review.reviews.ensure_no_captcha",
        lambda browser, max_attempts: {"solved": False, "reason": "no match"},
    )

    with pytest.raises(CaptchaDetectedError, match="no match"):
        scraper.scrape_all("111")


def test_a_solved_captcha_runs_the_review_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    browser = FakeBrowser(
        current_url=build_product_url("111"),
        pages=[api_page([review("a", 1)], has_more=False, total="1")],
        captcha=True,
    )

    def fake_solve(browser: FakeBrowser, max_attempts: int) -> dict[str, Any]:
        browser.captcha = False
        return {"solved": True, "reason": "ok"}

    monkeypatch.setattr("src.scraper.review.reviews.ensure_no_captcha", fake_solve)
    scraper = _scraper(browser, tmp_path)

    bundle = scraper.scrape_all("111")

    assert bundle["fetched_reviews"] == 1


def test_reviews_open_the_product_pdp_once(tmp_path: Path) -> None:
    browser = FakeBrowser(
        current_url="https://shop.tiktok.com/vn?local=en",
        pages=[api_page([], has_more=False, total="0")],
    )
    scraper = _scraper(browser, tmp_path)

    scraper.scrape_all("111")

    assert browser.navigations == [build_product_url("111")]


def test_renew_gate_solves_a_visible_captcha(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    browser = FakeBrowser(current_url=build_product_url("111"), captcha=True)

    def fake_solve(browser: FakeBrowser, max_attempts: int) -> dict[str, Any]:
        browser.captcha = False
        return {"solved": True, "reason": "ok"}

    monkeypatch.setattr("src.scraper.review.reviews.ensure_no_captcha", fake_solve)
    scraper = _scraper(browser, tmp_path)

    assert scraper._renew_gate("111") is True  # noqa: SLF001
    assert browser.navigations == []  # the cheap path does not rotate


def test_renew_gate_clears_storage_before_restarting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    browser = FakeBrowser(
        current_url=build_product_url("111"),
        captcha=False,
        challenge_on_clear=True,
    )

    def fake_solve(browser: FakeBrowser, max_attempts: int) -> dict[str, Any]:
        browser.captcha = False
        return {"solved": True, "reason": "ok"}

    monkeypatch.setattr("src.scraper.review.reviews.ensure_no_captcha", fake_solve)
    scraper = _scraper(browser, tmp_path)

    assert scraper._renew_gate("111") is True  # noqa: SLF001
    assert browser.restarts == 0  # the clear was enough; no profile churn
    assert ("Network.clearBrowserCookies", None) in browser.cdp_calls
    assert browser.navigations == [build_product_url("111")]


def test_renew_gate_rotates_the_ip_when_no_captcha(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    browser = FakeBrowser(current_url=build_product_url("111"), captcha=False)
    calls: list[tuple[str, int]] = []

    def fake_change(url: str, *, live_port: int | None = None) -> dict[str, Any]:
        calls.append((url, int(live_port or 0)))
        browser.captcha = True  # the new IP gets its own challenge
        return {"message": "rotated"}

    def fake_solve(browser: FakeBrowser, max_attempts: int) -> dict[str, Any]:
        browser.captcha = False
        return {"solved": True, "reason": "ok"}

    monkeypatch.setattr("src.scraper.review.reviews.change_ip", fake_change)
    monkeypatch.setattr("src.scraper.review.reviews.ensure_no_captcha", fake_solve)
    scraper = ReviewScraper(
        browser,  # type: ignore[arg-type]
        data_dir=str(tmp_path),
        partition=WEEK,
        page_timeout=5,
        change_ip_url="https://api.zingproxy.com/open/change-ip/test",
    )

    assert scraper._renew_gate("111") is True  # noqa: SLF001
    assert calls == [("https://api.zingproxy.com/open/change-ip/test", 0)]
    assert browser.restarts == 1  # clear, restart, then rotate
    assert browser.navigations == [
        build_product_url("111"),
        build_product_url("111"),
        build_product_url("111"),
    ]


def test_renew_gate_restarts_the_browser_for_a_new_challenge(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    browser = FakeBrowser(
        current_url=build_product_url("111"),
        captcha=False,
        challenge_on_restart=True,
    )
    change_calls: list[str] = []

    def fake_change(url: str, *, live_port: int | None = None) -> dict[str, Any]:
        change_calls.append(url)
        return {"message": "rotated"}

    def fake_solve(browser: FakeBrowser, max_attempts: int) -> dict[str, Any]:
        browser.captcha = False
        return {"solved": True, "reason": "ok"}

    monkeypatch.setattr("src.scraper.review.reviews.change_ip", fake_change)
    monkeypatch.setattr("src.scraper.review.reviews.ensure_no_captcha", fake_solve)
    scraper = ReviewScraper(
        browser,  # type: ignore[arg-type]
        data_dir=str(tmp_path),
        partition=WEEK,
        page_timeout=5,
        change_ip_url="https://api.zingproxy.com/open/change-ip/test",
    )

    assert scraper._renew_gate("111") is True  # noqa: SLF001
    assert browser.restarts == 1
    assert change_calls == []  # a restart was enough; no rotation burned
    assert browser.navigations == [build_product_url("111"), build_product_url("111")]


def test_renew_gate_gives_up_without_a_change_url(
    tmp_path: Path,
) -> None:
    browser = FakeBrowser(current_url=build_product_url("111"), captcha=False)
    scraper = _scraper(browser, tmp_path)

    assert scraper._renew_gate("111") is False  # noqa: SLF001
    assert browser.navigations == [build_product_url("111"), build_product_url("111")]


def test_success_payload_without_a_code_field(tmp_path: Path) -> None:
    page = {
        "status": 200,
        "payload": {
            "product_reviews": [review("a", 1)],
            "has_more": False,
            "total_reviews": "1",
        },
    }
    browser = FakeBrowser(current_url=build_product_url("111"), pages=[page])
    scraper = _scraper(browser, tmp_path)

    bundle = scraper.scrape_all("111")

    assert bundle["fetched_reviews"] == 1


def test_transient_navigation_error_is_retried(tmp_path: Path) -> None:
    browser = FakeBrowser(
        current_url=build_product_url("111"),
        pages=[api_page([review("a", 1)], has_more=False, total="1")],
        js_errors=1,
    )
    scraper = _scraper(browser, tmp_path)

    bundle = scraper.scrape_all("111")

    assert bundle["fetched_reviews"] == 1


def test_blocked_crawl_saves_a_resume_cursor(tmp_path: Path) -> None:
    browser = FakeBrowser(
        current_url=build_product_url("111"),
        pages=[api_page([review("a", 300)]), api_page([], code=10000)],
    )
    scraper = _scraper(browser, tmp_path)

    with pytest.raises(ReviewsBlockedError):
        scraper.scrape_all("111")

    stored = json.loads(
        reviews_path(str(tmp_path), "111", WEEK).read_text(encoding="utf-8")
    )
    assert stored["complete"] is False
    assert stored["next_page"] == 2
    assert [item["review_id"] for item in stored["reviews"]] == ["a"]


def test_rerun_resumes_from_the_saved_page(tmp_path: Path) -> None:
    previous = {
        "product_id": "111",
        "complete": False,
        "next_page": 3,
        "total_reviews": "5",
        "newest_review_time": 300,
        "reviews": [review("a", 300)],
    }
    save_json_atomic(reviews_path(str(tmp_path), "111", WEEK), previous)
    browser = FakeBrowser(
        current_url=build_product_url("111"),
        pages=[api_page([review("b", 100)], has_more=False, total="2")],
    )
    scraper = _scraper(browser, tmp_path)

    bundle = scraper.scrape_all("111")

    body = json.loads(browser.review_calls()[0][1])
    assert body["page_start"] == 3  # resumed, not page 1
    assert bundle["complete"] is True
    assert [item["review_id"] for item in bundle["reviews"]] == ["a", "b"]


def test_premature_has_more_false_keeps_walking(tmp_path: Path) -> None:
    browser = FakeBrowser(
        current_url=build_product_url("111"),
        pages=[
            api_page(
                [review(f"a{index}", 1000 - index) for index in range(60)],
                total="100",
            ),
            api_page(
                [review(f"b{index}", 900 - index) for index in range(30)],
                has_more=False,
                total="100",
            ),
            api_page(
                [review(f"c{index}", 800 - index) for index in range(10)],
                has_more=False,
                total="100",
            ),
        ],
    )
    scraper = _scraper(browser, tmp_path)

    bundle = scraper.scrape_all("111")

    assert len(browser.review_calls()) == 3
    assert bundle["complete"] is True
    assert len(bundle["reviews"]) == 100


def test_two_empty_pages_end_the_crawl(tmp_path: Path) -> None:
    browser = FakeBrowser(
        current_url=build_product_url("111"),
        pages=[
            api_page([review("a", 300)], total="3"),
            api_page([], total="3"),
            api_page([], total="3"),
        ],
    )
    scraper = _scraper(browser, tmp_path)

    bundle = scraper.scrape_all("111")

    assert len(browser.review_calls()) == 3
    assert bundle["complete"] is True
    assert [item["review_id"] for item in bundle["reviews"]] == ["a"]
