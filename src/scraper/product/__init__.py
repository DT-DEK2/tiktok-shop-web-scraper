"""Product task: PDP payload parsing and the page_data scraper."""

from __future__ import annotations

from src.scraper.product.parser import (
    STATUS_DELETED,
    STATUS_NOT_AVAILABLE_REGION,
    STATUS_OK,
    STATUS_UNAVAILABLE,
    ProductParseError,
    ProductUnavailableError,
    classify_product_error,
    extract_review_items,
    find_pdp_page,
    find_product_component,
    parse_product,
    validate_product_payload,
)
from src.scraper.product.product import (
    CaptchaDetectedError,
    LoginRequiredError,
    ProductScraper,
    build_product_url,
    build_shop_url,
    is_login_wall,
)
from src.scraper.product.product_config import (
    ProductConfigError,
    fetch_product_config,
    load_product_config,
)


__all__ = [
    "STATUS_DELETED",
    "STATUS_NOT_AVAILABLE_REGION",
    "STATUS_OK",
    "STATUS_UNAVAILABLE",
    "CaptchaDetectedError",
    "LoginRequiredError",
    "ProductConfigError",
    "ProductParseError",
    "ProductScraper",
    "ProductUnavailableError",
    "build_product_url",
    "build_shop_url",
    "classify_product_error",
    "extract_review_items",
    "fetch_product_config",
    "find_pdp_page",
    "find_product_component",
    "is_login_wall",
    "load_product_config",
    "parse_product",
    "validate_product_payload",
]
