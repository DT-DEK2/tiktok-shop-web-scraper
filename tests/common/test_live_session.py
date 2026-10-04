"""Offline tests for the notebook <-> CLI live-browser hand-off (ADR-011)."""

from __future__ import annotations

import json

from typing import TYPE_CHECKING

from src.scraper.common import live_session
from src.scraper.common.live_session import (
    LiveBrowser,
    clear_live_browser,
    load_live_browser,
    save_live_browser,
)


if TYPE_CHECKING:
    from pathlib import Path


def _state(profile_dir: Path) -> LiveBrowser:
    return LiveBrowser(cdp_port=43210, pid=4242, profile=str(profile_dir / "browser_0"))


def _reachable(monkeypatch, value: bool) -> None:
    monkeypatch.setattr(live_session, "_cdp_reachable", lambda port, timeout: value)


def test_save_load_and_clear_round_trip(tmp_path, monkeypatch) -> None:
    _reachable(monkeypatch, True)
    path = save_live_browser(_state(tmp_path), profile_dir=str(tmp_path))

    assert path == tmp_path / "live_browser.json"
    assert json.loads(path.read_text(encoding="utf-8"))["cdp_port"] == 43210
    assert load_live_browser(str(tmp_path)) == _state(tmp_path)

    clear_live_browser(str(tmp_path))
    assert not path.exists()
    assert load_live_browser(str(tmp_path)) is None


def test_load_returns_none_when_the_port_is_gone(tmp_path, monkeypatch) -> None:
    _reachable(monkeypatch, True)
    save_live_browser(_state(tmp_path), profile_dir=str(tmp_path))
    _reachable(monkeypatch, False)

    assert load_live_browser(str(tmp_path)) is None


def test_load_returns_none_for_a_missing_or_corrupt_file(tmp_path) -> None:
    assert load_live_browser(str(tmp_path)) is None

    (tmp_path / "live_browser.json").write_text("{not json", encoding="utf-8")
    assert load_live_browser(str(tmp_path)) is None

    (tmp_path / "live_browser.json").write_text("[1, 2]", encoding="utf-8")
    assert load_live_browser(str(tmp_path)) is None


def test_load_rejects_a_bad_port(tmp_path) -> None:
    for payload in (
        {"cdp_port": "x", "pid": 1, "profile": "p"},
        {"cdp_port": 0, "pid": 1, "profile": "p"},
        {"pid": 1, "profile": "p"},
    ):
        (tmp_path / "live_browser.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )
        assert load_live_browser(str(tmp_path)) is None
