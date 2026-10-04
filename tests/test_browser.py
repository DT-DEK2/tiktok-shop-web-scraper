"""Offline tests for the browser helpers used by the captcha solver."""

from __future__ import annotations

import json
import threading

from typing import Self

import pytest
import websocket

from src.utils.browser import browser as browser_module
from src.utils.browser.browser import ChromeBrowser, _flatten_frame_tree


def test_flatten_frame_tree_walks_children_depth_first() -> None:
    tree = {
        "frame": {"id": "MAIN", "url": "https://shop.tiktok.com/"},
        "childFrames": [
            {
                "frame": {"id": "F1", "url": "https://captcha.tiktok.com/"},
                "childFrames": [
                    {"frame": {"id": "F2", "url": "https://nested.test/"}},
                ],
            },
            {"frame": {"id": "F3", "url": "https://other.test/"}},
        ],
    }
    assert [frame["id"] for frame in _flatten_frame_tree(tree)] == [
        "MAIN",
        "F1",
        "F2",
        "F3",
    ]


def test_flatten_frame_tree_handles_an_empty_node() -> None:
    assert _flatten_frame_tree({}) == []


class _FakeSocket:
    """Minimal websocket stand-in; recv times out so the reader loop idles."""

    def __init__(self) -> None:
        self._release = threading.Event()
        self.closed = False

    def send(self, payload: str) -> None:
        pass

    def recv(self) -> str:
        self._release.wait(0.05)
        raise websocket.WebSocketTimeoutException

    def close(self) -> None:
        self.closed = True
        self._release.set()


class _FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> bool:
        return False


def test_attach_start_connects_without_launching(tmp_path, monkeypatch) -> None:
    browser = ChromeBrowser(attach_to=43333, profile=str(tmp_path / "profile"))
    calls: list[str] = []

    def fake_connect(wait_ws: float) -> None:
        browser._ws = _FakeSocket()  # noqa: SLF001 - simulate a live endpoint

    monkeypatch.setattr(browser, "_connect_ws", fake_connect)
    monkeypatch.setattr(
        browser,
        "send_cdp",
        lambda method, params=None, timeout=30.0: calls.append(method) or {},
    )
    monkeypatch.setattr(
        browser_module.subprocess,
        "Popen",
        lambda *args, **kwargs: pytest.fail("attach must not launch Chrome"),
    )

    browser.start()
    try:
        assert browser.is_alive is True
        assert browser.cdp_port == 43333
        assert calls == ["Page.enable", "Runtime.enable"]
        assert not (tmp_path / "profile").exists()
    finally:
        browser.close()
    assert browser.is_alive is False


def test_connect_ws_prefers_an_http_page(monkeypatch) -> None:
    targets = [
        {
            "type": "page",
            "url": "chrome://newtab/",
            "webSocketDebuggerUrl": "ws://newtab",
        },
        {
            "type": "page",
            "url": "https://shop.tiktok.com/",
            "webSocketDebuggerUrl": "ws://shop",
        },
    ]
    monkeypatch.setattr(
        browser_module.urllib.request,
        "urlopen",
        lambda request, timeout: _FakeResponse(json.dumps(targets).encode()),
    )
    connected: list[str] = []
    monkeypatch.setattr(
        browser_module.websocket,
        "create_connection",
        lambda url, timeout: connected.append(url) or _FakeSocket(),
    )

    browser = ChromeBrowser(attach_to=1)
    browser._connect_ws(1.0)  # noqa: SLF001 - the unit under test

    assert connected == ["ws://shop"]
