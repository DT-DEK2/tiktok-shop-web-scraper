"""Rotate the ZingProxy exit IP through the project's live Chrome.

The provider API (``api.zingproxy.com/open/...``) sits behind a Cloudflare
managed challenge: a plain HTTP client gets ``cf-mitigated: challenge`` and can
never pass it, while a real Chrome solves it once and keeps a ``cf_clearance``
cookie. This module reads that cookie from the live Chrome over CDP
(``browser_data/live_browser.json``, ADR-011), calls the API with plain
``requests`` and, when the cookie is missing or stale, falls back to a single
browser navigation that refreshes the cookie and performs the change in one go.
"""

from __future__ import annotations

import contextlib
import json
import time
import urllib.request

from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import requests
import websocket

from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from typing import Any


DEFAULT_PROFILE_DIR = "browser_data"
LIVE_STATE_FILE = "live_browser.json"

_CDP_TIMEOUT = 15.0
_POLL_SECONDS = 1.0
_CHALLENGE_STATUS_CODES = frozenset({403, 429, 503})
_READ_PAGE_JS = (
    "JSON.stringify({"
    "title: document.title,"
    "text: document.body ? document.body.innerText : ''"
    "})"
)


class ZingProxyError(RuntimeError):
    """The change-ip API could not be reached or answered."""


def live_cdp_port(profile_dir: str | Path = DEFAULT_PROFILE_DIR) -> int | None:
    """CDP port recorded by ``notebooks/login.ipynb``, or None when absent."""
    path = Path(profile_dir) / LIVE_STATE_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        port = int(raw["cdp_port"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return port if port > 0 else None


def is_challenge_response(status_code: int, text: str) -> bool:
    """True when the answer is a Cloudflare challenge, not API JSON."""
    if "Just a moment" in text[:1000] or "cf_chl_opt" in text[:3000]:
        return True
    return status_code in _CHALLENGE_STATUS_CODES


def pick_cf_clearance(cookies: Sequence[Mapping[str, Any]], host: str) -> str | None:
    """Newest ``cf_clearance`` value scoped to ``host`` (or a parent domain)."""
    best_expires = float("-inf")
    best_value: str | None = None
    for cookie in cookies:
        if cookie.get("name") != "cf_clearance":
            continue
        domain = str(cookie.get("domain", "")).lstrip(".")
        if domain and host != domain and not host.endswith(f".{domain}"):
            continue
        value = str(cookie.get("value") or "")
        if not value:
            continue
        expires = float(cookie.get("expires") or 0.0)
        if best_value is None or expires >= best_expires:
            best_expires, best_value = expires, value
    return best_value


def change_ip(
    change_url: str,
    *,
    live_port: int | None = None,
    profile_dir: str | Path = DEFAULT_PROFILE_DIR,
    http_timeout: float = 30.0,
    challenge_timeout: float = 90.0,
) -> dict[str, Any]:
    """Rotate the proxy exit IP behind ``change_url`` and return the API JSON.

    Uses the live Chrome only to read ``cf_clearance`` / refresh it after a 403;
    the happy path is a plain HTTP GET. Raises ``ZingProxyError`` when no live
    browser is available or the challenge cannot be cleared in time.
    """
    host = urlparse(change_url).hostname or ""
    port = live_port or live_cdp_port(profile_dir)
    if port is None:
        raise ZingProxyError(
            "no live Chrome found: start notebooks/login.ipynb or pass live_port"
        )
    cdp = _Cdp(port)
    try:
        user_agent = cdp.user_agent()
        clearance = pick_cf_clearance(cdp.cookies(), host)
        if clearance:
            result = _http_change(change_url, user_agent, clearance, http_timeout)
            if result is not None:
                logger.info("change-ip: rotated over HTTP with the live cf_clearance")
                return result
            logger.warning("change-ip: cf_clearance rejected, refreshing via Chrome")
        body = cdp.open_and_read(change_url, timeout=challenge_timeout)
    finally:
        cdp.close()

    try:
        result = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ZingProxyError("change-ip returned a non-JSON body") from exc
    if not isinstance(result, dict):
        raise ZingProxyError("change-ip returned an unexpected payload")
    logger.info("change-ip: rotated via Chrome after the Cloudflare challenge")
    return result


def _http_change(
    change_url: str, user_agent: str, clearance: str, timeout: float
) -> dict[str, Any] | None:
    """One HTTP attempt; ``None`` means Cloudflare refused the cookie."""
    response = requests.get(
        change_url,
        headers={"User-Agent": user_agent},
        cookies={"cf_clearance": clearance},
        timeout=timeout,
    )
    if is_challenge_response(response.status_code, response.text):
        return None
    try:
        response.raise_for_status()
    except requests.HTTPError as exc:
        raise ZingProxyError(
            f"change-ip HTTP {response.status_code}: {response.text[:200]}"
        ) from exc
    payload = response.json()
    if not isinstance(payload, dict):
        raise ZingProxyError("change-ip returned an unexpected payload")
    return payload


def _version_info(port: int) -> dict[str, Any]:
    url = f"http://127.0.0.1:{port}/json/version"
    try:
        with urllib.request.urlopen(url, timeout=_CDP_TIMEOUT) as response:  # noqa: S310
            return dict(json.loads(response.read().decode("utf-8")))
    except (OSError, ValueError) as exc:
        raise ZingProxyError(f"live Chrome CDP not reachable on port {port}") from exc


class _Cdp:
    """Minimal browser-level CDP client sharing one websocket."""

    def __init__(self, port: int) -> None:
        self.port = port
        socket_url = str(_version_info(port).get("webSocketDebuggerUrl", ""))
        if not socket_url:
            raise ZingProxyError(f"live Chrome on port {port} exposes no websocket")
        try:
            self._ws = websocket.create_connection(socket_url, timeout=_CDP_TIMEOUT)
        except (OSError, websocket.WebSocketException) as exc:
            raise ZingProxyError(
                f"cannot connect to the live Chrome on port {port}"
            ) from exc
        self._next_id = 0

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        self._next_id += 1
        message: dict[str, Any] = {"id": self._next_id, "method": method}
        if params is not None:
            message["params"] = params
        if session_id is not None:
            message["sessionId"] = session_id
        self._ws.send(json.dumps(message))
        while True:
            try:
                reply = json.loads(self._ws.recv())
            except websocket.WebSocketTimeoutException as exc:
                raise ZingProxyError(f"CDP timeout waiting for {method}") from exc
            if reply.get("id") != self._next_id:
                continue
            error = reply.get("error")
            if error:
                raise ZingProxyError(f"CDP {method}: {error.get('message', error)}")
            return dict(reply.get("result") or {})

    def user_agent(self) -> str:
        return str(_version_info(self.port).get("User-Agent", ""))

    def cookies(self) -> list[dict[str, Any]]:
        return [dict(cookie) for cookie in self.call("Storage.getCookies")["cookies"]]

    def open_and_read(self, url: str, *, timeout: float) -> str:
        """Open ``url`` in a background tab and wait for the challenge to clear."""
        target_id = str(self.call("Target.createTarget", {"url": url})["targetId"])
        session_id = str(
            self.call(
                "Target.attachToTarget", {"targetId": target_id, "flatten": True}
            )["sessionId"]
        )
        try:
            return self._poll_page(session_id, timeout=timeout)
        finally:
            with contextlib.suppress(ZingProxyError):
                self.call("Target.closeTarget", {"targetId": target_id})

    def _poll_page(self, session_id: str, *, timeout: float) -> str:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            reply = self._try_evaluate(session_id)
            if reply is not None:
                value = (reply.get("result") or {}).get("value")
                if isinstance(value, str) and value:
                    data = json.loads(value)
                    title = str(data.get("title", ""))
                    text = str(data.get("text", ""))
                    if "Just a moment" not in title and text.lstrip().startswith("{"):
                        return text
            time.sleep(_POLL_SECONDS)
        raise ZingProxyError(
            f"Cloudflare challenge did not clear within {timeout:.0f}s"
        )

    def _try_evaluate(self, session_id: str) -> dict[str, Any] | None:
        """Evaluate the page state; ``None`` while a navigation is in flight."""
        try:
            return self.call(
                "Runtime.evaluate",
                {"expression": _READ_PAGE_JS, "returnByValue": True},
                session_id=session_id,
            )
        except ZingProxyError:
            return None

    def close(self) -> None:
        with contextlib.suppress(OSError, websocket.WebSocketException):
            self._ws.close()


__all__ = [
    "DEFAULT_PROFILE_DIR",
    "LIVE_STATE_FILE",
    "ZingProxyError",
    "change_ip",
    "is_challenge_response",
    "live_cdp_port",
    "pick_cf_clearance",
]
