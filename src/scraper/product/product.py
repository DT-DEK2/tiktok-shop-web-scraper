"""Scrape one TikTok Shop product with the CDP browser.

Default source: the page's own PDP API, called with ``XMLHttpRequest`` from a
``shop.tiktok.com`` tab (the shop home page is opened once per browser session,
not one product page per id):

1. ``POST /api/shop/pdp_h5/page_data?seo_debugger=0`` (same-origin, cookies
   included) asking for the ``product_detail`` component; the response carries
   ``data.components_map[].component_data.product_info`` (verified 2026-10-04,
   no msToken/X-Bogus/X-Tts-Oec-Bsid needed);
2. a visible ``#captcha-verify-image`` means risk control blocked the page: the
   solver gets one chance (ADR-010) and then ``CaptchaDetectedError`` stops the
   batch instead of retrying blindly (see AGENTS.md).

``navigate=True`` keeps the legacy flow ported from
``scraper_tiktokweb_productId_v3.py`` (dataexpress pipeline): open
``https://shop.tiktok.com/view/product/<id>``, read the SSR JSON from
``#__MODERN_ROUTER_DATA__`` and, when the HTML has no SSR data, fall back to the
response body captured for the request whose URL contains ``__ssrDirect=true``.
"""

from __future__ import annotations

import base64
import json
import time

from http import HTTPStatus
from typing import TYPE_CHECKING, Any

from loguru import logger

from src.scraper.common.captcha import ensure_no_captcha
from src.scraper.product.parser import (
    ProductParseError,
    find_product_component,
    validate_product_payload,
)
from src.utils.browser.errors import ChromeError


if TYPE_CHECKING:
    from src.utils.browser.session import CDPBrowser


MODERN_ROUTER_DATA_SELECTOR = "#__MODERN_ROUTER_DATA__"
CAPTCHA_SELECTOR = "#captcha-verify-image"
SSR_DIRECT_MARKER = "__ssrDirect=true"
PDP_API_PATH = "/api/shop/pdp_h5/page_data?seo_debugger=0"
SHOP_ORIGIN = "shop.tiktok.com"
# The page_data envelope gates a risky request behind the verification check:
# the body is `{"code": 10000}` and the page may show the captcha.
VERIFICATION_CODE = 10000
# TikTok redirects a flagged session to the forced login wall after a solve.
LOGIN_URL_MARKERS = ("waf_force_login", "/login/")

_READ_ROUTER_DATA_JS = """(() => {
    const el = document.querySelector('#__MODERN_ROUTER_DATA__');
    if (!el) return null;
    try { return JSON.parse(el.textContent); } catch (e) { return null; }
})()"""

# ``run_js`` exposes positional args as ``arguments``. The page's own fetch is
# patched by the app (it parses JSON itself and hides the Response), so the
# request goes through XMLHttpRequest, which is not wrapped.
_FETCH_PDP_JS = """
const [productId, apiPath] = arguments;
const pageConfig = {
    global_fe_config: {},
    components_map: [
        {component_type: "product_detail", component_name: "product_detail", fe_config: {}},
    ],
};
const extraInfo = {
    route_info: {
        route_page_name: "product",
        route_product_id: productId,
        page_name: "product_detail",
    },
    cur_req_num: 1,
    web_pdp_version: 3,
};
const body = JSON.stringify({
    page_config: JSON.stringify(pageConfig),
    extra_info: JSON.stringify(extraInfo),
});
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


class CaptchaDetectedError(Exception):
    """The page shows a captcha; the batch must stop and be revisited later."""


class LoginRequiredError(Exception):
    """TikTok forced the login wall; a proxy or a logged-in profile is needed."""


def is_login_wall(url: str) -> bool:
    """True when the URL is the forced login redirect (``waf_force_login``)."""
    return any(marker in url for marker in LOGIN_URL_MARKERS)


def build_product_url(
    product_id: str, *, region: str = "VN", locale: str = "en"
) -> str:
    return f"https://shop.tiktok.com/view/product/{product_id}?region={region}&local={locale}"


def build_shop_url(*, region: str = "VN", locale: str = "en") -> str:
    """Shop home page: the warm-up tab for the fetch source."""
    return f"https://shop.tiktok.com/?region={region}&local={locale}"


class ProductScraper:
    """Extract the PDP payload for one product id."""

    def __init__(
        self,
        browser: CDPBrowser,
        *,
        region: str = "VN",
        locale: str = "en",
        page_timeout: int = 30,
        captcha_attempts: int = 3,
        navigate: bool = False,
    ) -> None:
        self.browser = browser
        self.region = region
        self.locale = locale
        self.page_timeout = page_timeout
        self.captcha_attempts = captcha_attempts
        self.navigate = navigate
        self._captcha_solved = False

    def url_for(self, product_id: str) -> str:
        """Canonical product URL for this session's region/locale."""
        return build_product_url(product_id, region=self.region, locale=self.locale)

    def scrape(self, product_id: str) -> dict[str, Any]:
        """Return ``{product_id, url, data, html}`` or raise."""
        url = build_product_url(product_id, region=self.region, locale=self.locale)
        if self.navigate:
            payload = self._scrape_navigate(product_id, url)
            html = self.browser.page_source()
        else:
            payload = self._scrape_fetch(product_id)
            html = None
        validate_product_payload(product_id, payload)
        return {"product_id": product_id, "url": url, "data": payload, "html": html}

    # ------------------------------------------------------------------
    # Fetch source (default): the page's own PDP API from one shop tab
    # ------------------------------------------------------------------

    def _scrape_fetch(self, product_id: str) -> dict[str, Any]:
        self._ensure_shop_page(product_id)
        for _ in range(2):
            self._guard_captcha(product_id)
            logger.info(f"[fetch] {product_id}: {PDP_API_PATH}")
            result = self.browser.run_js(
                _FETCH_PDP_JS,
                product_id,
                PDP_API_PATH,
                timeout=float(self.page_timeout),
            )
            payload = self._payload_from_fetch(product_id, result)
            code = payload.get("code")
            if code == 0:
                return payload
            if code == VERIFICATION_CODE:
                # Verification gate: solve a captcha if the page shows one and
                # retry once; a still-gated request is a block, not a failure.
                logger.warning(
                    f"[fetch] {product_id}: verification required (code {code})"
                )
                continue
            raise ProductParseError(
                f"pdp_h5 fetch for {product_id} returned code {code}: "
                f"{payload.get('message')}"
            )
        raise CaptchaDetectedError(
            f"pdp_h5 fetch for {product_id}: verification required "
            f"(code {VERIFICATION_CODE})"
        )

    def _ensure_shop_page(self, product_id: str) -> None:
        """Keep the tab on ``shop.tiktok.com``; open the home page once."""
        if SHOP_ORIGIN in self._current_url():
            return
        logger.info(f"[fetch] {product_id}: opening the shop home page")
        self.browser.navigate(
            build_shop_url(region=self.region, locale=self.locale), wait_load=False
        )
        self._captcha_solved = False

    def _guard_captcha(self, product_id: str) -> None:
        """Solve a visible captcha once per page; a second one stops the batch."""
        if self.browser.query_selector(CAPTCHA_SELECTOR) is None:
            return
        if self._captcha_solved:
            raise CaptchaDetectedError(
                f"captcha returned on product {product_id} after a solve"
            )
        self._solve_captcha(product_id)
        self._captcha_solved = True

    def _payload_from_fetch(self, product_id: str, result: Any) -> dict[str, Any]:
        if not isinstance(result, dict):
            raise ProductParseError(f"pdp_h5 fetch for {product_id} returned no result")
        payload = result.get("payload")
        status = result.get("status")
        if status != HTTPStatus.OK or not isinstance(payload, dict):
            # A blocked fetch swaps the page for a captcha or the login wall.
            self._guard_captcha(product_id)
            current_url = self._current_url()
            if is_login_wall(current_url):
                raise LoginRequiredError(
                    f"TikTok redirected {product_id} to the login wall "
                    f"({current_url[:120]}); use a proxy or a logged-in profile"
                )
            raise ProductParseError(
                f"pdp_h5 fetch for {product_id} failed (HTTP {status})"
            )
        return payload

    # ------------------------------------------------------------------
    # Navigate source (``--navigate``): legacy PDP page flow
    # ------------------------------------------------------------------

    def _scrape_navigate(self, product_id: str, url: str) -> dict[str, Any]:
        captured: dict[str, str] = {}

        def on_response(message: dict[str, Any]) -> None:
            params = message.get("params")
            if not isinstance(params, dict):
                return
            response = params.get("response")
            if not isinstance(response, dict):
                return
            response_url = str(response.get("url", ""))
            if (
                SSR_DIRECT_MARKER in response_url
                and response.get("status") == HTTPStatus.OK
            ):
                request_id = params.get("requestId")
                if isinstance(request_id, str):
                    captured["request_id"] = request_id

        self.browser.add_listener("Network.responseReceived", on_response)
        self.browser.enable_network()
        try:
            logger.info(f"[scrape] {product_id}: {url}")
            self.browser.navigate(url, wait_load=False)
            return self._wait_for_payload(product_id, captured)
        finally:
            self.browser.remove_listener("Network.responseReceived", on_response)

    # ------------------------------------------------------------------
    # Payload acquisition (navigate source)
    # ------------------------------------------------------------------

    def _wait_for_payload(
        self, product_id: str, captured: dict[str, str]
    ) -> dict[str, Any]:
        deadline = time.monotonic() + self.page_timeout
        solved_captcha = False
        while time.monotonic() < deadline:
            if self.browser.query_selector(CAPTCHA_SELECTOR) is not None:
                if solved_captcha:
                    raise CaptchaDetectedError(
                        f"captcha returned on product {product_id} after a solve"
                    )
                self._solve_captcha(product_id)
                solved_captcha = True
                # Fresh window: after the solve the page still has to render.
                deadline = time.monotonic() + self.page_timeout
                continue
            payload = self._payload_from_dom()
            if payload is not None:
                logger.debug(f"[scrape] {product_id}: payload from SSR DOM")
                return payload
            request_id = captured.get("request_id")
            if request_id:
                payload = self._payload_from_capture(request_id)
                if payload is not None:
                    logger.debug(f"[scrape] {product_id}: payload from __ssrDirect")
                    return payload
            current_url = self._current_url()
            if is_login_wall(current_url):
                raise LoginRequiredError(
                    f"TikTok redirected {product_id} to the login wall "
                    f"({current_url[:120]}); use a proxy or a logged-in profile"
                )
            time.sleep(1.0)
        raise ProductParseError(
            f"no PDP payload for {product_id} within {self.page_timeout}s"
        )

    def _solve_captcha(self, product_id: str) -> None:
        """Try the solver once; ``CaptchaDetectedError`` when it cannot solve."""
        if self.captcha_attempts <= 0:
            raise CaptchaDetectedError(
                f"captcha on product {product_id} (solver disabled)"
            )
        logger.warning(
            f"[captcha] {product_id}: detected, solving "
            f"(max {self.captcha_attempts} attempt(s))"
        )
        result = ensure_no_captcha(self.browser, max_attempts=self.captcha_attempts)
        # The solver may not recognise an unknown DOM; the visible
        # #captcha-verify-image is the ground truth, so re-check it.
        if not result.get("solved") or not self._wait_captcha_gone():
            reason = result.get("reason", "solve failed")
            logger.warning(f"[captcha] {product_id}: solve failed: {result}")
            raise CaptchaDetectedError(f"captcha on product {product_id}: {reason}")
        logger.info(f"[captcha] {product_id}: solved ({result.get('reason', 'ok')})")

    def _wait_captcha_gone(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.browser.query_selector(CAPTCHA_SELECTOR) is None:
                return True
            time.sleep(0.5)
        return False

    def _current_url(self) -> str:
        try:
            value = self.browser.run_js("location.href", timeout=5.0)
            return str(value or "")
        except ChromeError:
            return ""

    def _payload_from_dom(self) -> dict[str, Any] | None:
        data = self.browser.run_js(
            _READ_ROUTER_DATA_JS, timeout=float(self.page_timeout)
        )
        if not isinstance(data, dict):
            return None
        return data if find_product_component(data) is not None else None

    def _payload_from_capture(self, request_id: str) -> dict[str, Any] | None:
        try:
            result = self.browser.send_cdp(
                "Network.getResponseBody", {"requestId": request_id}, timeout=10.0
            )
        except ChromeError as exc:
            logger.debug(f"[scrape] response body expired: {exc}")
            return None
        body = result.get("body")
        if not isinstance(body, str):
            return None
        if result.get("base64Encoded"):
            body = base64.b64decode(body).decode("utf-8", errors="replace")
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            return None
        if isinstance(data, dict) and find_product_component(data) is not None:
            return data
        return None
