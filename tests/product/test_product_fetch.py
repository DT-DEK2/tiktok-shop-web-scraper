"""Offline tests for the fetch product source (pdp_h5/page_data)."""

from __future__ import annotations

from typing import Any

import pytest

from src.scraper.product.parser import ProductParseError
from src.scraper.product.product import (
    PDP_API_PATH,
    CaptchaDetectedError,
    LoginRequiredError,
    ProductScraper,
    build_product_url,
    build_shop_url,
)


HOME = "https://shop.tiktok.com/vn?local=en&region=VN"
LOGIN_WALL = "https://www.tiktok.com/login/?enter_method=waf_force_login"


def api_payload(product_id: str = "111") -> dict[str, Any]:
    return {
        "code": 0,
        "message": "success",
        "data": {
            "global_fe_config": {},
            "components_map": [
                {
                    "component_type": "product_detail",
                    "component_name": "product_detail",
                    "fe_config": {},
                    "component_data": {
                        "error_code": 0,
                        "error_message": "success",
                        "product_info": {
                            "product_id": product_id,
                            "title": f"Product {product_id}",
                            "skus": [],
                        },
                    },
                }
            ],
        },
    }


def dom_payload(product_id: str = "111") -> dict[str, Any]:
    return {
        "loaderData": {
            "(region)/pdp/(product_name_slug$)/(product_id)/page": {
                "page_config": {
                    "components_map": [
                        {
                            "component_type": "product_info",
                            "component_data": {
                                "error_code": 0,
                                "product_info": {
                                    "product_id": product_id,
                                    "title": f"Product {product_id}",
                                },
                            },
                        }
                    ]
                }
            }
        }
    }


class FakeBrowser:
    """Duck-typed CDPBrowser for the scraper unit tests."""

    attached = False

    def __init__(
        self,
        *,
        current_url: str = HOME,
        fetch_result: Any | None = None,
        router_payload: dict[str, Any] | None = None,
        captcha: bool = False,
        post_fetch_url: str | None = None,
    ) -> None:
        self.current_url = current_url
        self.fetch_result = fetch_result
        self.router_payload = router_payload
        self.captcha = captcha
        self.post_fetch_url = post_fetch_url
        self.navigations: list[str] = []
        self.js_calls: list[tuple[str, tuple[Any, ...]]] = []

    def run_js(self, expression: str, *args: Any, timeout: float = 30.0) -> Any:
        self.js_calls.append((expression, args))
        if "location.href" in expression:
            return self.current_url
        if "__MODERN_ROUTER_DATA__" in expression:
            return self.router_payload
        if self.post_fetch_url is not None:
            self.current_url = self.post_fetch_url
        return self.fetch_result

    def query_selector(self, selector: str) -> object | None:
        if self.captcha and selector == "#captcha-verify-image":
            return object()
        return None

    def navigate(self, url: str, *, wait_load: bool = True) -> None:
        self.navigations.append(url)
        self.current_url = url

    def page_source(self) -> str:
        return "<html>product</html>"

    def add_listener(self, *args: Any, **kwargs: Any) -> None:
        pass

    def remove_listener(self, *args: Any, **kwargs: Any) -> None:
        pass

    def enable_network(self) -> None:
        pass


def test_fetch_uses_the_shop_page_and_skips_the_html() -> None:
    browser = FakeBrowser(fetch_result={"status": 200, "payload": api_payload()})
    scraper = ProductScraper(browser)  # type: ignore[arg-type]

    record = scraper.scrape("111")

    assert record["data"] == api_payload()
    assert record["html"] is None
    assert record["url"] == build_product_url("111")
    assert browser.navigations == []
    fetch_calls = [
        args
        for expression, args in browser.js_calls
        if "__MODERN_ROUTER_DATA__" not in expression
    ]
    assert ("111", PDP_API_PATH) in fetch_calls


def test_fetch_warms_up_on_the_shop_home_page_when_needed() -> None:
    browser = FakeBrowser(
        current_url="about:blank",
        fetch_result={"status": 200, "payload": api_payload()},
    )
    scraper = ProductScraper(browser)  # type: ignore[arg-type]

    scraper.scrape("111")

    assert browser.navigations == [build_shop_url()]


def test_fetch_rejects_an_api_error_code() -> None:
    browser = FakeBrowser(
        fetch_result={"status": 200, "payload": {"code": 999, "message": "blocked"}}
    )
    scraper = ProductScraper(browser)  # type: ignore[arg-type]

    with pytest.raises(ProductParseError, match="999"):
        scraper.scrape("111")


def test_fetch_http_error_checks_the_login_wall() -> None:
    browser = FakeBrowser(
        fetch_result={"status": 403, "payload": None},
        post_fetch_url=LOGIN_WALL,
    )
    scraper = ProductScraper(browser)  # type: ignore[arg-type]

    with pytest.raises(LoginRequiredError, match="login wall"):
        scraper.scrape("111")


def test_fetch_stops_when_the_captcha_cannot_be_solved(monkeypatch) -> None:
    browser = FakeBrowser(captcha=True)
    scraper = ProductScraper(browser)  # type: ignore[arg-type]
    monkeypatch.setattr(
        "src.scraper.product.product.ensure_no_captcha",
        lambda browser, max_attempts: {"solved": False, "reason": "no match"},
    )

    with pytest.raises(CaptchaDetectedError, match="no match"):
        scraper.scrape("111")


def test_navigate_mode_still_returns_the_page_html() -> None:
    browser = FakeBrowser(router_payload=dom_payload())
    scraper = ProductScraper(browser, navigate=True)  # type: ignore[arg-type]

    record = scraper.scrape("111")

    assert record["html"] == "<html>product</html>"
    assert record["data"] == dom_payload()
    assert browser.navigations == [build_product_url("111")]


def test_fetch_blocks_after_two_verification_codes() -> None:
    browser = FakeBrowser(fetch_result={"status": 200, "payload": {"code": 10000}})
    scraper = ProductScraper(browser)  # type: ignore[arg-type]

    with pytest.raises(CaptchaDetectedError, match="verification required"):
        scraper.scrape("111")

    fetch_calls = [args for _, args in browser.js_calls if args and args[0] == "111"]
    assert len(fetch_calls) == 2  # one retry, then the batch stops
