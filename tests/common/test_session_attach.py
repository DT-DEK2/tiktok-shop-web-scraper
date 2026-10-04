"""Offline tests for CDPBrowser attach mode (ADR-011)."""

from __future__ import annotations

from src.utils.browser.browser import ChromeBrowser
from src.utils.browser.session import CDPBrowser


def test_attach_skips_proxy_and_launch(monkeypatch) -> None:
    started: list[int] = []

    def fake_start(self: ChromeBrowser, wait_ws: float = 10.0) -> None:
        started.append(self.cdp_port)

    monkeypatch.setattr(ChromeBrowser, "start", fake_start)
    browser = CDPBrowser(attach_port=9123, proxy_url="10.0.0.1:8080:user:pass")

    assert browser.attached is True
    assert browser.cdp_port == 9123

    browser.start()

    assert started == [9123]
    assert browser._transport is None  # noqa: SLF001 - the point of the test
    assert browser.browser.attach_to == 9123


def test_a_fresh_session_is_not_attached() -> None:
    browser = CDPBrowser(proxy_url="")

    assert browser.attached is False
    assert browser.cdp_port == 0
