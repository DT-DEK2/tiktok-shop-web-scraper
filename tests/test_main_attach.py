"""Offline tests for the CLI auto-attach wiring (ADR-011)."""

from __future__ import annotations

import main as main_module

from src.scraper.common.live_session import LiveBrowser


def _live(monkeypatch) -> None:
    monkeypatch.setattr(
        main_module,
        "load_live_browser",
        lambda profile_dir: LiveBrowser(cdp_port=9333, pid=7, profile="browser_0"),
    )


def test_browser_attaches_when_a_live_browser_is_registered(monkeypatch) -> None:
    _live(monkeypatch)

    browser = main_module._browser(no_proxy=False, attach=True)  # noqa: SLF001

    assert browser.attached is True
    assert browser.cdp_port == 9333


def test_browser_launches_with_no_attach_or_without_a_live_browser(monkeypatch) -> None:
    _live(monkeypatch)

    fresh = main_module._browser(no_proxy=True, attach=False)  # noqa: SLF001
    assert fresh.attached is False

    monkeypatch.setattr(main_module, "load_live_browser", lambda profile_dir: None)
    unregistered = main_module._browser(no_proxy=True, attach=True)  # noqa: SLF001
    assert unregistered.attached is False


def test_scrape_accepts_no_attach() -> None:
    args = main_module.build_parser().parse_args(
        ["scrape", "--no-attach", "--limit", "1"]
    )

    assert args.no_attach is True


def test_scrape_accepts_no_upload() -> None:
    args = main_module.build_parser().parse_args(
        ["scrape", "--no-upload", "--limit", "1"]
    )

    assert args.no_upload is True


def test_scrape_accepts_navigate() -> None:
    args = main_module.build_parser().parse_args(
        ["scrape", "--navigate", "--limit", "1"]
    )

    assert args.navigate is True
