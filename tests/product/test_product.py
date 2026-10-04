"""Offline tests for the product URL and risk-control helpers."""

from __future__ import annotations

from src.scraper.product.product import (
    _READ_ROUTER_DATA_JS,
    build_product_url,
    is_login_wall,
)


def test_build_product_url() -> None:
    assert (
        build_product_url("111")
        == "https://shop.tiktok.com/view/product/111?region=VN&local=en"
    )
    assert (
        build_product_url("111", region="US", locale="vi")
        == "https://shop.tiktok.com/view/product/111?region=US&local=vi"
    )


def test_is_login_wall_matches_the_forced_redirect() -> None:
    url = (
        "https://www.tiktok.com/login/?enter_from=product_detail"
        "&enter_method=waf_force_login&redirect_url=https%3A%2F%2Fshop.tiktok.com"
    )
    assert is_login_wall(url) is True
    assert is_login_wall("https://shop.tiktok.com/view/product/1") is False
    assert is_login_wall("") is False


def test_read_router_data_js_is_immediately_invoked() -> None:
    """run_js evaluates as-is; a bare arrow function would not run (regression)."""
    stripped = _READ_ROUTER_DATA_JS.strip()
    assert stripped.startswith("(() =>")
    assert stripped.endswith(")()")
