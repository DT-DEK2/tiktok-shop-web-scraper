"""Pure parsing for TikTok Shop PDP payloads (no browser, no network).

Two payload shapes are handled (from `jobs/tiktokweb` v3 in the dataexpress pipeline):

- DOM SSR: the JSON inside ``#__MODERN_ROUTER_DATA__``; ``page_config`` lives under
  ``loaderData["(region)/pdp/(product_name_slug$)/(product_id)/page"]``.
- API fallback: the body of the response whose URL contains ``__ssrDirect=true``;
  ``page_config`` is at the payload top level.
"""

from __future__ import annotations

from typing import Any


PDP_PAGE_KEYS = (
    "(region)/pdp/(product_name_slug$)/(product_id)/page",
    "(product_name_slug$)/(product_id)/page",
)

# ``product_info`` is the DOM SSR component; the pdp_h5/page_data API returns
# the same data as a ``product_detail`` component.
PRODUCT_COMPONENT_TYPES = ("product_info", "product_detail")

BRAND_PROPERTY_NAMES = {"thương hiệu", "thuong hieu", "brand"}

# Raw-record status values (docs/decisions/ADR-016-status-records.md).
STATUS_OK = "ok"
STATUS_DELETED = "deleted"
STATUS_NOT_AVAILABLE_REGION = "not_available_region"
STATUS_UNAVAILABLE = "unavailable"

# TikTok serves an unavailable product as a component error stub instead of
# product_info. 23002002 is the observed "get product detail not exist"; the
# region gate is the PDP's `ec_shop_pdp_pdt_region_error_title` branch.
DELETED_ERROR_CODE = 23002002
_NOT_AVAILABLE_MARKERS = ("not available", "unavailable", "not exist")
_REGION_MARKERS = ("region", "country")


class ProductParseError(ValueError):
    """The payload does not contain a parseable ``product_info`` component."""


class ProductUnavailableError(ProductParseError):
    """TikTok answered with an error stub instead of product data.

    The pipeline stores the real status in the raw record (deleted, region
    locked or another unavailable reason) and keeps the batch going.
    """

    def __init__(self, product_id: str, error_code: Any, error_message: str) -> None:
        self.product_id = product_id
        self.error_code = error_code
        self.error_message = error_message
        self.status = classify_product_error(error_code, error_message)
        super().__init__(
            f"product {product_id}: TikTok returned error {error_code}: {error_message}"
        )


def classify_product_error(error_code: Any, error_message: str) -> str:
    """Map a component error stub to a raw-record status value."""
    if error_code == DELETED_ERROR_CODE:
        return STATUS_DELETED
    text = str(error_message or "").lower()
    if not any(marker in text for marker in _NOT_AVAILABLE_MARKERS):
        return STATUS_UNAVAILABLE
    if any(marker in text for marker in _REGION_MARKERS):
        return STATUS_NOT_AVAILABLE_REGION
    if "not exist" in text:
        return STATUS_DELETED
    return STATUS_UNAVAILABLE


def find_pdp_page(payload: dict[str, Any]) -> dict[str, Any]:
    """Return the PDP page object for either payload shape."""
    loader = payload.get("loaderData")
    if isinstance(loader, dict):
        for key in PDP_PAGE_KEYS:
            page = loader.get(key)
            if isinstance(page, dict):
                return page
        for value in loader.values():
            if isinstance(value, dict) and isinstance(value.get("page_config"), dict):
                return value
    return payload


def find_product_component(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Return ``component_data`` of the product component, if present.

    Three shapes are handled: DOM SSR and ``__ssrDirect`` (``product_info``
    under ``page_config.components_map``) and the ``pdp_h5/page_data`` API
    response (``product_detail`` under ``data.components_map``).
    """
    pages: list[dict[str, Any]] = [find_pdp_page(payload)]
    api_data = payload.get("data")
    if isinstance(api_data, dict):
        pages.append(api_data)
    for page in pages:
        for components in _components_maps(page):
            for component in components:
                if not isinstance(component, dict):
                    continue
                if component.get("component_type") not in PRODUCT_COMPONENT_TYPES:
                    continue
                data = component.get("component_data")
                if isinstance(data, dict):
                    return data
    return None


def _components_maps(page: dict[str, Any]) -> list[list[Any]]:
    """Component lists of a page: under ``page_config`` and at the top level."""
    maps: list[list[Any]] = []
    page_config = page.get("page_config")
    if isinstance(page_config, dict) and isinstance(
        page_config.get("components_map"), list
    ):
        maps.append(page_config["components_map"])
    if isinstance(page.get("components_map"), list):
        maps.append(page["components_map"])
    return maps


def extract_review_items(component: dict[str, Any]) -> list[dict[str, Any]]:
    """Map the first-screen reviews a payload carries, if any.

    The web SSR payload currently exposes only the review count; the sibling
    Android capture carries ``review_items``. Both shapes are accepted so the
    parser keeps working when the web payload starts including items.
    """
    product_info = _as_dict(component.get("product_info"))
    review_model = _as_dict(product_info.get("review_model")) or _as_dict(
        component.get("product_review")
    )
    reviews: list[dict[str, Any]] = []
    for item in _as_list(review_model.get("review_items")):
        if not isinstance(item, dict):
            continue
        review = _as_dict(item.get("review"))
        user = _as_dict(item.get("review_user"))
        reviews.append(
            {
                "rating": review.get("rating"),
                "text": review.get("display_text"),
                "timestamp": review.get("review_timestamp_fmt"),
                "user": user.get("name"),
                "sku": item.get("sku_specification"),
            }
        )
    return reviews


def validate_product_payload(
    product_id: str, payload: dict[str, Any]
) -> dict[str, Any]:
    """Return ``component_data`` after checking it carries a usable product.

    Raises ``ProductParseError`` when the payload has no ``product_info``
    component or the component is an error stub (a deleted/unavailable product
    renders it with ``error_code`` instead of data).
    """
    component = find_product_component(payload)
    if component is None:
        raise ProductParseError(f"no product_info component for {product_id}")
    product_info = _as_dict(component.get("product_info"))
    if not product_info:
        code = component.get("error_code")
        message = str(component.get("error_message") or "empty product_info")
        raise ProductUnavailableError(product_id, code, message)
    return component


def parse_product(product_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Flatten a PDP payload into the fields this project stores.

    Two payload generations are handled: the older dataexpress shape nests the
    product under ``product_model``/``review_model``/``seller_model``; the
    current SSR payload exposes the same fields directly on ``product_info``
    (``title``, ``skus``, ``seller``, ``review``).
    """
    component = validate_product_payload(product_id, payload)
    product_info = _as_dict(component.get("product_info"))
    page = find_pdp_page(payload)
    product_model = _as_dict(product_info.get("product_model"))
    flat = {} if product_model else product_info
    seller = (
        _as_dict(component.get("shop_info"))
        or _as_dict(product_info.get("seller_model"))
        or _as_dict(flat.get("seller"))
    )
    review = _as_dict(product_info.get("review_model")) or _as_dict(flat.get("review"))
    promotion_price = _as_dict(
        _as_dict(
            _as_dict(product_info.get("promotion_model")).get("promotion_product_price")
        ).get("skus_price")
    )
    min_price = _as_dict(
        _as_dict(
            _as_dict(product_info.get("promotion_model")).get("promotion_product_price")
        ).get("min_price")
    )

    return {
        "product_id": str(
            product_model.get("product_id") or flat.get("product_id") or product_id
        ),
        "title": product_model.get("name") or flat.get("title"),
        "sold_count": product_model.get("sold_count") or flat.get("sold_count"),
        "brand_name": _extract_brand(product_model) or _extract_brand(flat),
        "images_product": _extract_images(product_model) or _extract_images(flat),
        "seller_id": seller.get("seller_id")
        or seller.get("shop_id")
        or product_model.get("seller_id")
        or flat.get("seller_id"),
        "seller_name": seller.get("shop_name") or seller.get("name"),
        "seller_avatar": _first_url(seller.get("shop_logo"))
        or _first_url(seller.get("avatar")),
        "seller_product_count": seller.get("on_sell_product_count")
        or seller.get("display_on_sell_product_count")
        or seller.get("product_count"),
        "seller_location": seller.get("region"),
        "sku_default": min_price.get("sku_id") or flat.get("default_sku_id"),
        "skus": _map_skus(product_model, flat, promotion_price),
        "product_rating": review.get("product_overall_score")
        or review.get("product_rating"),
        "review_count": review.get("product_review_count")
        or review.get("review_count"),
        "review_items": extract_review_items(component),
        "categories": _extract_categories(component),
        "country_code": _as_dict(page.get("region_info")).get("sale_region"),
        "link_product": _as_dict(page.get("route_info")).get("request_url"),
    }


def _map_skus(
    product_model: dict[str, Any],
    flat: dict[str, Any],
    promotion_price: dict[str, Any],
) -> list[dict[str, Any]]:
    """SKUs from either generation: nested ``product_model`` or flat ``skus``."""
    skus: list[dict[str, Any]] = []
    if not product_model:
        for sku in _as_list(flat.get("skus")):
            if not isinstance(sku, dict):
                continue
            price = _as_dict(sku.get("price"))
            skus.append(
                {
                    "sku_id": str(sku.get("sku_id", "")),
                    "stock": sku.get("stock"),
                    "price": price.get("sale_price_decimal"),
                    "currency": price.get("currency_name"),
                    "discount": price.get("discount_decimal"),
                    "original_price": price.get("origin_price_decimal"),
                }
            )
        return skus
    for sku in _as_list(product_model.get("skus")):
        if not isinstance(sku, dict):
            continue
        sku_id = str(sku.get("sku_id", ""))
        price = _as_dict(promotion_price.get(sku_id))
        skus.append(
            {
                "sku_id": sku_id,
                "stock": _as_dict(sku.get("sku_quantity")).get("available_quantity"),
                "price": price.get("sale_price_decimal"),
                "currency": price.get("currency_name"),
                "discount": price.get("discount_decimal"),
                "original_price": price.get("origin_price_decimal"),
            }
        )
    return skus


def _extract_brand(product_model: dict[str, Any]) -> str | None:
    for prop in _as_list(product_model.get("product_properties")):
        if not isinstance(prop, dict):
            continue
        name = str(prop.get("property_name", "")).strip().lower()
        if name not in BRAND_PROPERTY_NAMES:
            continue
        for value in _as_list(prop.get("property_values")):
            if isinstance(value, dict) and value.get("property_value_name"):
                return str(value["property_value_name"]).strip()
    # Current SSR shape: ``specifications`` is a flat list of name/value pairs.
    for spec in _as_list(product_model.get("specifications")):
        if not isinstance(spec, dict):
            continue
        name = str(spec.get("name", "")).strip().lower()
        if name in BRAND_PROPERTY_NAMES and spec.get("value"):
            return str(spec["value"]).strip()
    return None


def _extract_images(source: Any) -> list[str]:
    """Image URLs from ``{"images": [...]}`` or a bare image list."""
    raw = (
        _as_list(source.get("images")) if isinstance(source, dict) else _as_list(source)
    )
    images: list[str] = []
    for image in raw:
        if isinstance(image, dict):
            url = _first_url(image)
            if url:
                images.append(url)
    return images


def _extract_categories(component: dict[str, Any]) -> list[dict[str, Any]]:
    raw = _as_list(component.get("categories"))
    if not raw:
        category_info = _as_dict(component.get("category_info"))
        raw = _as_list(category_info.get("recommended_categories"))
    categories: list[dict[str, Any]] = []
    for order, category in enumerate(raw, start=1):
        if not isinstance(category, dict):
            continue
        categories.append(
            {
                "level": category.get("level", order),
                "category_id": category.get("category_id"),
                "category_name": category.get("category_name"),
            }
        )
    return categories


def _first_url(media: Any) -> str:
    if not isinstance(media, dict):
        return ""
    urls = _as_list(media.get("url_list"))
    return str(urls[0]) if urls else ""


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []
