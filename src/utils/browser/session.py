"""High-level browser session: local proxy middleware + real Chrome over CDP.

The proxy middleware starts first on a free local port; Chrome is then launched
with ``--proxy-server=127.0.0.1:<port>`` so the authenticated upstream proxy is
handled by our own code, not by Chrome. One ``CDPBrowser`` owns one Chrome
profile and one proxy instance, so several workers can run side by side.

With ``attach_port`` the session drives an already-running Chrome (the login
notebook, ADR-011) instead of launching one: no proxy middleware is created
here because the live browser already owns its transport.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Self

from loguru import logger

from src.utils.browser.browser import ChromeBrowser
from src.utils.proxy import AsyncTransport, parse_proxy_url


if TYPE_CHECKING:
    from src.utils.browser.element import ElementHandle
    from src.utils.proxy.url import ProxyConfig


JsonDict = dict[str, Any]


class CDPBrowser:
    """One Chrome session (optionally behind the local proxy middleware)."""

    def __init__(
        self,
        *,
        browser_id: int = 0,
        proxy_url: str = "",
        proxy_protocol: str = "http",
        profile_dir: str = "browser_data",
        headless: bool = False,
        keep_profile: bool = True,
        block_images: bool = False,
        chrome_path: str = "",
        page_timeout: int = 30,
        lang: str = "",
        attach_port: int = 0,
    ) -> None:
        self.browser_id = browser_id
        self.page_timeout = page_timeout
        # Attach mode: connect to a Chrome kept alive elsewhere (the login
        # notebook) instead of launching one; the live browser owns its proxy
        # transport already (ADR-011).
        self._attach_port = int(attach_port)
        self._proxy_config: ProxyConfig | None = None
        if not self._attach_port:
            self._proxy_config = parse_proxy_url(proxy_url, protocol=proxy_protocol)
        self._profile_dir = profile_dir
        self._headless = headless
        self._keep_profile = keep_profile
        self._block_images = block_images
        self._chrome_path = chrome_path
        self._lang = lang
        self._transport: AsyncTransport | None = None
        self._browser: ChromeBrowser | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        if self._attach_port:
            logger.info(
                f"Browser {self.browser_id}: attach -> 127.0.0.1:{self._attach_port}"
            )
            self._browser = ChromeBrowser(attach_to=self._attach_port)
            self._browser.start()
            return

        proxy_arg = ""
        if self._proxy_config is not None:
            self._transport = AsyncTransport(
                upstream_host=self._proxy_config.host,
                upstream_port=self._proxy_config.port,
                upstream_protocol=self._proxy_config.protocol,
                username=self._proxy_config.username,
                password=self._proxy_config.password,
            )
            self._transport.start()
            proxy_arg = f"127.0.0.1:{self._transport.port}"
            logger.info(
                f"Browser {self.browser_id}: proxy -> "
                f"{self._proxy_config.protocol}://{self._proxy_config.host}:"
                f"{self._proxy_config.port}"
            )
        else:
            logger.info(f"Browser {self.browser_id}: direct connection (no proxy)")

        profile = Path(self._profile_dir) / f"browser_{self.browser_id}"
        self._browser = ChromeBrowser(
            profile=str(profile),
            proxy=proxy_arg,
            headless=self._headless,
            keep_profile=self._keep_profile,
            block_images=self._block_images,
            chrome_path=self._chrome_path,
            lang=self._lang,
        )
        self._browser.start()

    def close(self) -> None:
        if self._browser is not None:
            self._browser.close()
            self._browser = None
        if self._transport is not None:
            self._transport.stop()
            self._transport = None

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    @property
    def is_alive(self) -> bool:
        return self._browser is not None and self._browser.is_alive

    @property
    def attached(self) -> bool:
        """True when this session drives a live Chrome it does not own."""
        return self._attach_port > 0

    @property
    def cdp_port(self) -> int:
        """CDP port of the Chrome in use (0 before start)."""
        if self._browser is not None:
            return self._browser.cdp_port
        return self._attach_port

    @property
    def browser(self) -> ChromeBrowser:
        if self._browser is None:
            raise RuntimeError("CDPBrowser is not started")
        return self._browser

    def health_check(self) -> bool:
        """Return True when a restart happened; restart proxy/browser if dead."""
        if not self.is_alive:
            logger.warning(f"Browser {self.browser_id}: not alive, restarting")
            self.close()
            self.start()
            return True
        transport = self._transport
        if transport is not None and not transport.check_upstream():
            logger.warning(
                f"Browser {self.browser_id}: proxy not reachable, restarting"
            )
            self.close()
            self.start()
            return True
        return False

    # ------------------------------------------------------------------
    # Passthrough to ChromeBrowser
    # ------------------------------------------------------------------

    def navigate(self, url: str, *, wait_load: bool = True) -> None:
        self.browser.navigate(
            url, timeout=float(self.page_timeout), wait_load=wait_load
        )

    def run_js(self, expression: str, *args: Any, timeout: float = 30.0) -> Any:
        return self.browser.run_js(expression, *args, timeout=timeout)

    def run_js_frames(
        self, expression: str, *, timeout: float = 15.0
    ) -> list[JsonDict]:
        return self.browser.run_js_frames(expression, timeout=timeout)

    def mouse_move(self, x: float, y: float, *, buttons: int = 0) -> None:
        self.browser.mouse_move(x, y, buttons=buttons)

    def mouse_press(self, x: float, y: float) -> None:
        self.browser.mouse_press(x, y)

    def mouse_release(self, x: float, y: float) -> None:
        self.browser.mouse_release(x, y)

    def page_source(self, timeout: float = 10.0) -> str | None:
        return self.browser.page_source(timeout=timeout)

    def query_selector(self, css: str) -> ElementHandle | None:
        return self.browser.query_selector(css)

    def wait_for_selector(self, css: str, *, timeout: float = 30.0) -> ElementHandle:
        return self.browser.wait_for_selector(css, timeout=timeout)

    def send_cdp(
        self, method: str, params: JsonDict | None = None, *, timeout: float = 30.0
    ) -> JsonDict:
        return self.browser.send_cdp(method, params, timeout=timeout)

    def add_listener(self, event: str, handler: Any) -> None:
        self.browser.add_listener(event, handler)

    def remove_listener(self, event: str, handler: Any) -> None:
        self.browser.remove_listener(event, handler)

    def enable_network(self) -> None:
        self.browser.enable_network()


__all__ = ["CDPBrowser"]
