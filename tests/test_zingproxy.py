"""Offline tests for the ZingProxy change-ip helper (no network, no Chrome)."""

from __future__ import annotations

import json

import pytest

from src.utils.proxy import zingproxy
from src.utils.proxy.zingproxy import (
    ZingProxyError,
    change_ip,
    is_challenge_response,
    live_cdp_port,
    pick_cf_clearance,
)


CHANGE_URL = "https://api.zingproxy.com/open/change-ip/key"
CHALLENGE = "<html><title>Just a moment...</title><script>cf_chl_opt</script>"
CLEARANCE_COOKIE = {
    "name": "cf_clearance",
    "domain": ".zingproxy.com",
    "value": "clearance",
    "expires": 1791041841.0,
}


def test_is_challenge_response_detects_cloudflare() -> None:
    assert is_challenge_response(403, CHALLENGE)
    assert is_challenge_response(200, "Just a moment...")
    assert is_challenge_response(503, "")
    assert not is_challenge_response(200, '{"status":"success"}')
    assert not is_challenge_response(400, '{"status":"error"}')


def test_pick_cf_clearance_matches_the_host_domain() -> None:
    cookies = [
        {"name": "cf_clearance", "domain": ".other.com", "value": "wrong"},
        {"name": "_ga", "domain": ".zingproxy.com", "value": "noise"},
        CLEARANCE_COOKIE,
    ]

    assert pick_cf_clearance(cookies, "api.zingproxy.com") == "clearance"
    assert pick_cf_clearance(cookies, "api.other.com") == "wrong"
    assert pick_cf_clearance(cookies, "example.org") is None


def test_pick_cf_clearance_prefers_the_newest() -> None:
    cookies = [
        {**CLEARANCE_COOKIE, "value": "old", "expires": 10.0},
        {**CLEARANCE_COOKIE, "value": "new", "expires": 20.0},
    ]

    assert pick_cf_clearance(cookies, "api.zingproxy.com") == "new"


def test_live_cdp_port_reads_the_handoff_file(tmp_path) -> None:
    (tmp_path / "live_browser.json").write_text(
        json.dumps({"cdp_port": 45897, "pid": 1, "profile": "x"}), encoding="utf-8"
    )

    assert live_cdp_port(tmp_path) == 45897


def test_live_cdp_port_rejects_missing_or_bad_files(tmp_path) -> None:
    assert live_cdp_port(tmp_path) is None

    (tmp_path / "live_browser.json").write_text("{not json", encoding="utf-8")
    assert live_cdp_port(tmp_path) is None

    (tmp_path / "live_browser.json").write_text(
        json.dumps({"cdp_port": 0}), encoding="utf-8"
    )
    assert live_cdp_port(tmp_path) is None


class _FakeCdp:
    def __init__(self, cookies, navigation_result: str = "") -> None:
        self._cookies = cookies
        self._navigation_result = navigation_result
        self.navigated: list[str] = []
        self.closed = False

    def user_agent(self) -> str:
        return "Mozilla/5.0 (Test) Chrome/154.0.0.0"

    def cookies(self):
        return self._cookies

    def open_and_read(self, url: str, *, timeout: float) -> str:
        self.navigated.append(url)
        return self._navigation_result

    def close(self) -> None:
        self.closed = True


def _install_fake_cdp(monkeypatch, fake: _FakeCdp) -> _FakeCdp:
    monkeypatch.setattr(zingproxy, "_Cdp", lambda port: fake)
    return fake


def test_change_ip_uses_http_when_the_cookie_is_valid(monkeypatch) -> None:
    fake = _install_fake_cdp(monkeypatch, _FakeCdp(cookies=[CLEARANCE_COOKIE]))
    monkeypatch.setattr(
        zingproxy, "_http_change", lambda *args, **kwargs: {"status": "success"}
    )

    result = change_ip(CHANGE_URL, live_port=45897)

    assert result == {"status": "success"}
    assert fake.navigated == []
    assert fake.closed


def test_change_ip_falls_back_to_chrome_when_the_cookie_is_stale(monkeypatch) -> None:
    fake = _install_fake_cdp(
        monkeypatch,
        _FakeCdp(
            cookies=[CLEARANCE_COOKIE],
            navigation_result='{"status": "success", "via": "chrome"}',
        ),
    )
    monkeypatch.setattr(zingproxy, "_http_change", lambda *args, **kwargs: None)

    result = change_ip(CHANGE_URL, live_port=45897)

    assert result == {"status": "success", "via": "chrome"}
    assert fake.navigated == [CHANGE_URL]
    assert fake.closed


def test_change_ip_navigates_when_there_is_no_cookie(monkeypatch) -> None:
    fake = _install_fake_cdp(
        monkeypatch,
        _FakeCdp(cookies=[], navigation_result='{"status": "success"}'),
    )

    def fail(*args, **kwargs):
        raise AssertionError("HTTP must not be tried without a cf_clearance")

    monkeypatch.setattr(zingproxy, "_http_change", fail)

    assert change_ip(CHANGE_URL, live_port=45897) == {"status": "success"}
    assert fake.navigated == [CHANGE_URL]


def test_change_ip_requires_a_live_chrome(tmp_path) -> None:
    with pytest.raises(ZingProxyError):
        change_ip(CHANGE_URL, profile_dir=tmp_path)
