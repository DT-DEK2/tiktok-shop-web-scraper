#!/usr/bin/env python3
"""Verify that a ZingProxy change-ip key rotates the proxy exit IP.

For each argument (a bare API key or a full ``change-ip`` URL):

1. resolve the proxy from the open API: ``open/get-proxy/<key>``;
2. fetch ``https://ipinfo.io/json`` through that proxy (before; ipify is the
   fallback when ipinfo rate-limits);
3. fetch ``open/change-ip/<key>`` to rotate the exit IP;
4. fetch the exit IP again (after) and report whether it changed.

The ZingProxy open API sits behind Cloudflare, so API calls go through the
project's real Chrome (``CDPBrowser``, ADR-007); ipinfo goes through the
upstream proxy with ``requests``. ``--http-api`` skips Chrome and calls the API
with a browser-like HTTP client instead; that only works on networks
Cloudflare does not challenge. Keys are credentials, so they stay out of
source and are passed on the command line.

    uv run python scripts/dev/zingproxy_check.py \
        "https://api.zingproxy.com/open/change-ip/<key>"

Exit codes: 0 = every key rotated, 1 = at least one key did not.
"""

from __future__ import annotations

import argparse
import json
import sys
import time

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self
from urllib.parse import parse_qs, quote, urlparse


REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import requests  # noqa: E402

from curl_cffi import requests as curl_requests  # noqa: E402

from src.settings import settings  # noqa: E402
from src.utils.browser.errors import ChromeError  # noqa: E402
from src.utils.browser.session import CDPBrowser  # noqa: E402
from src.utils.proxy import parse_proxy_url  # noqa: E402


DESCRIPTION = "Verify that a ZingProxy change-ip key rotates the proxy exit IP."
API_ORIGIN = "https://api.zingproxy.com"
HTTP_OK = 200
IPINFO_URL = "https://ipinfo.io/json"
IPIFY_URL = "https://api.ipify.org?format=json"
IP_CHECK_URLS = (IPINFO_URL, IPIFY_URL)
JSON_POLL_SECONDS = 1.0
DEFAULT_WAIT_SECONDS = 60.0
DEFAULT_POLL_SECONDS = 5.0
DEFAULT_TIMEOUT = 30.0
DEFAULT_BROWSER_ID = 9
IPINFO_FIELDS = ("city", "region", "country", "org")


@dataclass(frozen=True)
class CheckResult:
    """One key's before/after picture."""

    key: str
    note: str
    proxy: str
    before_ip: str
    before_detail: str
    message: str
    after_ip: str
    after_detail: str
    rotated: bool
    error: str


def key_from_argument(value: str) -> str:
    """Return the API key from a bare key or an open-API URL."""
    text = value.strip().rstrip("/")
    query = parse_qs(urlparse(text).query)
    keys = query.get("key")
    if keys:
        return keys[0]
    if "://" in text:
        return text.rsplit("/", 1)[-1]
    return text


def http_proxy_from_payload(payload: dict[str, Any]) -> str | None:
    """Return the raw ``httpProxy`` string (``ip:port:user:pass``) if present."""
    proxy = payload.get("proxy")
    if not isinstance(proxy, dict):
        return None
    raw = proxy.get("httpProxy")
    return raw if isinstance(raw, str) and raw else None


def note_from_payload(payload: dict[str, Any]) -> str:
    """Return the user-assigned proxy note, if the API sent one."""
    proxy = payload.get("proxy")
    note = proxy.get("note") if isinstance(proxy, dict) else None
    return str(note or "").strip()


def to_requests_proxy(raw: str) -> str:
    """Turn the API's ``ip:port:user:pass`` into a proxy URL for requests."""
    config = parse_proxy_url(raw)
    if config is None:
        raise ValueError(f"empty proxy string: {raw!r}")
    auth = ""
    if config.username:
        auth = f"{quote(config.username, safe='')}:{quote(config.password, safe='')}@"
    return f"{config.protocol}://{auth}{config.host}:{config.port}"


def ip_description(data: dict[str, Any]) -> str:
    """One-line location/network summary from an ipinfo payload."""
    return ", ".join(str(data[field]) for field in IPINFO_FIELDS if data.get(field))


def get_ip_json(url: str, proxy: str, *, timeout: float) -> dict[str, Any]:
    """GET one IP-echo endpoint through the proxy, validating the body."""
    response = requests.get(
        url,
        proxies={"http": proxy, "https": proxy},
        timeout=timeout,
    )
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict) or not data.get("ip"):
        raise ValueError(f"unexpected body from {url}: {data!r}")
    if str(data.get("status")) == "429":
        raise ValueError(f"rate limited by {url}")
    return data


def fetch_exit_ip(proxy: str, *, timeout: float) -> tuple[str, str]:
    """Return ``(ip, detail)`` for the proxy's exit, ipinfo first, ipify next."""
    reasons: list[str] = []
    for url in IP_CHECK_URLS:
        try:
            data = get_ip_json(url, proxy, timeout=timeout)
        except (requests.RequestException, ValueError) as exc:
            reasons.append(f"{url}: {exc}")
            continue
        if url == IPINFO_URL:
            return str(data["ip"]), ip_description(data)
        return str(data["ip"]), "ipify fallback"
    raise RuntimeError("; ".join(reasons))


class OpenApiClient:
    """ZingProxy open-API client (real Chrome by default, HTTP with --http-api)."""

    def __init__(self, *, use_browser: bool, browser_id: int, timeout: float) -> None:
        self._use_browser = use_browser
        self._browser_id = browser_id
        self._timeout = timeout
        self._browser: CDPBrowser | None = None

    def __enter__(self) -> Self:
        if self._use_browser:
            self._browser = CDPBrowser(
                browser_id=self._browser_id,
                profile_dir=settings.profile_dir,
                headless=settings.headless,
                chrome_path=settings.chrome_path,
                page_timeout=int(self._timeout),
            )
            self._browser.start()
        return self

    def __exit__(self, *args: object) -> None:
        if self._browser is not None:
            self._browser.close()
            self._browser = None

    def get_json(self, path: str) -> dict[str, Any]:
        """GET an open-API path and return its JSON object."""
        url = f"{API_ORIGIN}{path}"
        if self._browser is not None:
            payload = self._browser_json(url)
        else:
            payload = self._http_json(url)
        if not isinstance(payload, dict):
            raise TypeError(f"unexpected API payload from {url}: {payload!r}")
        return payload

    def _http_json(self, url: str) -> Any:
        response = curl_requests.get(url, impersonate="chrome", timeout=self._timeout)
        if response.status_code != HTTP_OK:
            raise RuntimeError(
                f"HTTP {response.status_code} from {url}; Cloudflare may be "
                "challenging this network, rerun without --http-api"
            )
        return response.json()

    def _browser_json(self, url: str) -> Any:
        browser = self._browser
        if browser is None:
            raise RuntimeError("browser client is not started")
        browser.navigate(url, wait_load=False)
        deadline = time.monotonic() + self._timeout
        last = ""
        while time.monotonic() < deadline:
            time.sleep(JSON_POLL_SECONDS)
            try:
                body = browser.run_js("document.body ? document.body.innerText : ''")
            except ChromeError as exc:
                # The Cloudflare challenge navigates mid-evaluation.
                last = f"js error: {exc}"
                continue
            text = str(body or "").strip()
            if not text.startswith("{"):
                last = text
                continue
            try:
                payload = json.loads(text)
            except json.JSONDecodeError:
                last = text
                continue
            if isinstance(payload, dict):
                return payload
            last = text
        raise RuntimeError(
            f"no JSON body from {url} within {self._timeout:.0f}s: {last[:160]!r}"
        )


def check_key(
    client: OpenApiClient,
    key: str,
    *,
    wait_seconds: float,
    poll_seconds: float,
    timeout: float,
) -> CheckResult:
    """Resolve one key's proxy, rotate it and compare ipinfo before/after."""
    before_payload = client.get_json(f"/open/get-proxy/{key}")
    raw_proxy = http_proxy_from_payload(before_payload)
    if raw_proxy is None:
        raise RuntimeError(f"no httpProxy for key {key[:12]}...: {before_payload!r}")
    before_ip, before_detail = fetch_exit_ip(
        to_requests_proxy(raw_proxy), timeout=timeout
    )

    rotation = client.get_json(f"/open/change-ip/{key}")
    message = str(rotation.get("message") or "").replace("\n", " ").strip()
    rotated_raw = http_proxy_from_payload(rotation)
    after_proxy = to_requests_proxy(rotated_raw or raw_proxy)

    after: tuple[str, str] | None = None
    last_error = ""
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        time.sleep(poll_seconds)
        try:
            current_ip, current_detail = fetch_exit_ip(after_proxy, timeout=timeout)
        except (requests.RequestException, ValueError, RuntimeError) as exc:
            last_error = str(exc)
            continue
        if current_ip != before_ip:
            after = (current_ip, current_detail)
            break

    return CheckResult(
        key=key,
        note=note_from_payload(before_payload),
        proxy=raw_proxy,
        before_ip=before_ip,
        before_detail=before_detail,
        message=message,
        after_ip=after[0] if after else "",
        after_detail=after[1] if after else "",
        rotated=after is not None,
        error=last_error if after is None else "",
    )


def print_result(index: int, total: int, result: CheckResult) -> None:
    """Print one key's report."""
    print(f"[{index}/{total}] key {result.key}")
    print(f"  note  : {result.note or '-'}")
    print(f"  proxy : {result.proxy}")
    print(f"  before: {result.before_ip}  {result.before_detail}")
    print(f"  change: {result.message or '-'}")
    if result.rotated:
        print(f"  after : {result.after_ip}  {result.after_detail}")
        print("  result: IP changed")
    else:
        print(f"  after : still {result.before_ip}")
        print(f"  result: IP did NOT change ({result.error or 'no detail'})")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(description=DESCRIPTION)
    parser.add_argument(
        "keys",
        nargs="+",
        help="ZingProxy key, change-ip URL or get-proxy URL (one or more)",
    )
    parser.add_argument(
        "--wait-seconds",
        type=float,
        default=DEFAULT_WAIT_SECONDS,
        help=f"how long to wait for the new IP (default {DEFAULT_WAIT_SECONDS:g}s)",
    )
    parser.add_argument(
        "--poll-seconds",
        type=float,
        default=DEFAULT_POLL_SECONDS,
        help=f"ipinfo poll interval while waiting (default {DEFAULT_POLL_SECONDS:g}s)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"single-request timeout (default {DEFAULT_TIMEOUT:g}s)",
    )
    parser.add_argument(
        "--http-api",
        action="store_true",
        help="call the API with curl_cffi instead of the real Chrome",
    )
    parser.add_argument(
        "--browser-id",
        type=int,
        default=DEFAULT_BROWSER_ID,
        help=f"Chrome profile id for the API calls (default {DEFAULT_BROWSER_ID})",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the check; return the process exit code."""
    args = parse_args(argv if argv is not None else sys.argv[1:])
    failures = 0
    with OpenApiClient(
        use_browser=not args.http_api,
        browser_id=args.browser_id,
        timeout=args.timeout,
    ) as client:
        for index, argument in enumerate(args.keys, start=1):
            key = key_from_argument(argument)
            try:
                result = check_key(
                    client,
                    key,
                    wait_seconds=args.wait_seconds,
                    poll_seconds=args.poll_seconds,
                    timeout=args.timeout,
                )
            except Exception as exc:  # noqa: BLE001 - report and keep going
                failures += 1
                print(f"[{index}/{len(args.keys)}] key {key}: FAILED: {exc}")
                continue
            print_result(index, len(args.keys), result)
            if not result.rotated:
                failures += 1
    print(f"\nsummary: {len(args.keys) - failures}/{len(args.keys)} keys rotated")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
