"""cmd_scrape exit codes: terminal failures are data, only a block fails."""

from __future__ import annotations

from typing import Any, Self

import main as main_module

from src.scraper.common.pipeline import ScrapeResult


class _DummyBrowser:
    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> bool:
        return False


def _scrape(
    monkeypatch: Any, results: list[ScrapeResult], *, merge_ok: bool = True
) -> int:
    monkeypatch.setattr(main_module, "_collect_product_ids", lambda args: ["111"])
    monkeypatch.setattr(main_module, "_browser", lambda **kwargs: _DummyBrowser())
    monkeypatch.setattr(main_module, "run_scrape", lambda *args, **kwargs: results)
    monkeypatch.setattr(main_module, "_merge_batch", lambda **kwargs: merge_ok)
    args = main_module.build_parser().parse_args(
        ["scrape", "--product-id", "111", "--no-reviews"]
    )
    return main_module.cmd_scrape(args)


def test_exit_zero_when_only_terminal_failures(monkeypatch) -> None:
    results = [
        ScrapeResult(product_id="111", ok=True, status="ok"),
        ScrapeResult(product_id="222", ok=False, status="deleted"),
    ]

    assert _scrape(monkeypatch, results) == 0


def test_exit_one_when_blocked(monkeypatch) -> None:
    results = [ScrapeResult(product_id="111", ok=False, status="blocked", blocked=True)]

    assert _scrape(monkeypatch, results) == 1


def test_exit_one_when_merge_fails(monkeypatch) -> None:
    results = [ScrapeResult(product_id="111", ok=True, status="ok")]

    assert _scrape(monkeypatch, results, merge_ok=False) == 1
