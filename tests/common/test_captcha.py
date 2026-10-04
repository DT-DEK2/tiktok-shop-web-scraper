"""Offline tests for the captcha solver plumbing (no browser, no network)."""

from __future__ import annotations

from typing import Any

from src.scraper.common import captcha


class FakeBrowser:
    """Records input calls and replays canned JS results per call."""

    def __init__(
        self,
        run_js_results: list[Any] | None = None,
        frame_results: list[Any] | None = None,
    ) -> None:
        self.run_js_results = list(run_js_results or [])
        self.frame_results = list(frame_results or [])
        self.moves: list[tuple[float, float, int]] = []
        self.presses: list[tuple[float, float]] = []
        self.releases: list[tuple[float, float]] = []

    def run_js(self, expression: str, *args: Any, timeout: float = 30.0) -> Any:
        return self.run_js_results.pop(0) if self.run_js_results else None

    def run_js_frames(
        self, expression: str, *, timeout: float = 15.0
    ) -> list[dict[str, Any]]:
        return self.frame_results.pop(0) if self.frame_results else []

    def mouse_move(self, x: float, y: float, *, buttons: int = 0) -> None:
        self.moves.append((x, y, buttons))

    def mouse_press(self, x: float, y: float) -> None:
        self.presses.append((x, y))

    def mouse_release(self, x: float, y: float) -> None:
        self.releases.append((x, y))


def _slider(x: float = 100.0) -> dict[str, float]:
    return {"x": x, "y": 200.0, "w": 40.0, "h": 40.0}


def test_detect_captcha_main_frame_puzzle() -> None:
    browser = FakeBrowser(
        run_js_results=[{"puzzle": True, "rotate": False, "sliderRect": _slider()}]
    )
    det = captcha.detect_captcha(browser)
    assert det["puzzle"] is True
    assert det["isMainFrame"] is True
    assert det["frameId"] == "main"


def test_detect_captcha_falls_back_to_iframe() -> None:
    browser = FakeBrowser(
        run_js_results=[{"puzzle": False, "rotate": False}, {}],
        frame_results=[
            [
                {"frameId": "main", "url": "https://shop.tiktok.com/", "value": {}},
                {
                    "frameId": "FRAME1",
                    "url": "https://captcha.tiktok.com/",
                    "value": {"puzzle": True, "rotate": False},
                },
            ]
        ],
    )
    det = captcha.detect_captcha(browser)
    assert det["frameId"] == "FRAME1"
    assert det["isMainFrame"] is False
    assert det["frameUrl"] == "https://captcha.tiktok.com/"


def test_detect_captcha_legacy_shop_dom() -> None:
    legacy = {
        "puzzle": True,
        "rotate": False,
        "legacy": True,
        "imgs": [{"naturalW": 552}, {"naturalW": 110}],
        "sliderRect": _slider(),
        "trackRect": {"x": 281.0, "y": 478.0, "w": 340.0, "h": 44.0},
    }
    browser = FakeBrowser(run_js_results=[{"puzzle": False, "rotate": False}, legacy])
    det = captcha.detect_captcha(browser)
    assert det["puzzle"] is True
    assert det["legacy"] is True
    assert det["isMainFrame"] is True


def test_detect_captcha_returns_empty_when_none() -> None:
    browser = FakeBrowser(run_js_results=[{}, {}], frame_results=[[]])
    assert captcha.detect_captcha(browser) == {}


def test_pick_frame_value_returns_none_for_unknown_frame() -> None:
    frames = [{"frameId": "main", "value": 1}]
    assert captcha._pick_frame_value(frames, "main") == 1  # noqa: SLF001
    assert captcha._pick_frame_value(frames, "other") is None  # noqa: SLF001


def test_img_base64_pads_data_urls() -> None:
    browser = FakeBrowser()
    value = captcha._img_base64(  # noqa: SLF001
        browser, {"frameId": "main"}, "data:image/png;base64,QUJD"
    )
    assert value == "QUJD"


def test_human_move_drags_with_buttons_held() -> None:
    browser = FakeBrowser()
    captcha._human_move(browser, 0.0, 0.0, 120.0, 0.0)  # noqa: SLF001
    assert browser.moves
    assert all(buttons == 1 for _, _, buttons in browser.moves)
    assert abs(browser.moves[-1][0] - 120.0) <= 0.5


def test_press_handle_detects_movement() -> None:
    det = {"puzzle": True, "isMainFrame": True, "sliderRect": _slider(100.0)}
    moved = {"puzzle": True, "isMainFrame": True, "sliderRect": _slider(110.0)}
    browser = FakeBrowser(run_js_results=[moved])
    ok, fresh, x, _ = captcha._press_handle(browser, det)  # noqa: SLF001
    assert ok is True
    assert fresh is moved
    assert x == 100.0 + 40.0 / 2 + 8.0
    assert browser.presses and not browser.releases


def test_press_handle_releases_a_stuck_handle() -> None:
    det = {"puzzle": True, "isMainFrame": True, "sliderRect": _slider(100.0)}
    stuck = {"puzzle": True, "isMainFrame": True, "sliderRect": _slider(100.0)}
    browser = FakeBrowser(run_js_results=[stuck])
    ok, _, _, _ = captcha._press_handle(browser, det)  # noqa: SLF001
    assert ok is False
    assert browser.releases


def test_ensure_no_captcha_reports_an_unrecognised_captcha() -> None:
    browser = FakeBrowser()
    assert captcha.ensure_no_captcha(browser, wait_timeout=0) == {
        "solved": False,
        "detected": False,
        "reason": "captcha not recognised",
    }


def test_wait_for_captcha_times_out_on_an_unknown_dom() -> None:
    browser = FakeBrowser()
    assert captcha.wait_for_captcha(browser, timeout=0.05, poll=0.01) == {}


def test_ensure_no_captcha_dispatches_to_the_puzzle_solver(monkeypatch) -> None:
    browser = FakeBrowser(
        run_js_results=[{"puzzle": True, "isMainFrame": True, "sliderRect": _slider()}]
    )
    calls: list[str] = []
    monkeypatch.setattr(
        captcha,
        "solve_puzzle",
        lambda browser, max_attempts=3: calls.append("puzzle") or {"solved": True},
    )
    result = captcha.ensure_no_captcha(browser, max_attempts=2)
    assert result == {"solved": True, "detected": True}
    assert calls == ["puzzle"]


def test_ensure_no_captcha_dispatches_to_the_rotate_solver(monkeypatch) -> None:
    browser = FakeBrowser(
        run_js_results=[{"rotate": True, "isMainFrame": True, "sliderRect": _slider()}]
    )
    calls: list[str] = []
    monkeypatch.setattr(
        captcha,
        "solve_rotate",
        lambda browser, max_attempts=3: calls.append("rotate") or {"solved": True},
    )
    result = captcha.ensure_no_captcha(browser, max_attempts=2)
    assert result == {"solved": True, "detected": True}
    assert calls == ["rotate"]
