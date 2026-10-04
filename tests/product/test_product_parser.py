import pytest

from src.scraper.product.parser import (
    STATUS_DELETED,
    STATUS_NOT_AVAILABLE_REGION,
    STATUS_UNAVAILABLE,
    ProductParseError,
    ProductUnavailableError,
    classify_product_error,
    extract_review_items,
    find_product_component,
    parse_product,
    validate_product_payload,
)


def component_data() -> dict:
    return {
        "error_code": 0,
        "product_info": {
            "product_model": {
                "product_id": "111",
                "name": "Test product",
                "sold_count": 42,
                "seller_id": "999",
                "images": [
                    {"url_list": ["https://img/1.jpg", "https://img/1b.jpg"]},
                    {"url_list": ["https://img/2.jpg"]},
                ],
                "product_properties": [
                    {
                        "property_name": "Brand",
                        "property_values": [{"property_value_name": "Acme"}],
                    }
                ],
                "skus": [
                    {"sku_id": "sku-1", "sku_quantity": {"available_quantity": 7}}
                ],
            },
            "review_model": {"product_overall_score": 4.5, "product_review_count": 10},
            "promotion_model": {
                "promotion_product_price": {
                    "skus_price": {
                        "sku-1": {
                            "sale_price_decimal": "100.00",
                            "currency_name": "VND",
                            "discount_decimal": "10",
                            "origin_price_decimal": "110.00",
                        }
                    },
                    "min_price": {"sku_id": "sku-1"},
                }
            },
        },
        "shop_info": {
            "seller_id": "999",
            "shop_name": "Shop",
            "shop_logo": {"url_list": ["https://img/logo.jpg"]},
            "region": "VN",
            "on_sell_product_count": 12,
        },
        "categories": [{"level": 1, "category_id": "c1", "category_name": "Cat"}],
        "category_info": {},
    }


def dom_payload() -> dict:
    return {
        "loaderData": {
            "(region)/pdp/(product_name_slug$)/(product_id)/page": {
                "page_config": {
                    "components_map": [
                        {
                            "component_type": "product_info",
                            "component_data": component_data(),
                        }
                    ]
                },
                "region_info": {"sale_region": "VN"},
                "route_info": {
                    "request_url": "https://shop.tiktok.com/view/product/111"
                },
            }
        }
    }


def flat_component_data() -> dict:
    """Current SSR shape: product fields live directly on ``product_info``."""
    return {
        "error_code": 0,
        "product_info": {
            "product_id": "111",
            "title": "Flat product",
            "sold_count": 1176,
            "seller_id": "999",
            "images": [{"url_list": ["https://img/flat.jpg"]}],
            "specifications": [{"name": "Brand", "value": "Acme"}],
            "default_sku_id": "sku-9",
            "skus": [
                {
                    "sku_id": "sku-9",
                    "stock": 9,
                    "price": {
                        "sale_price_decimal": "893874",
                        "currency_name": "VND",
                        "sale_price_format": "893.874",
                    },
                }
            ],
            "seller": {
                "seller_id": "999",
                "name": "Shop Flat",
                "avatar": {"url_list": ["https://img/flat-logo.jpg"]},
                "product_count": "3925",
            },
            "review": {"product_rating": 3.6, "review_count": 5},
        },
        "category_info": {},
    }


def flat_dom_payload() -> dict:
    return {
        "loaderData": {
            "(region)/pdp/(product_name_slug$)/(product_id)/page": {
                "page_config": {
                    "components_map": [
                        {
                            "component_type": "product_info",
                            "component_data": flat_component_data(),
                        }
                    ]
                },
                "region_info": {"sale_region": "VN"},
                "route_info": {
                    "request_url": "https://shop.tiktok.com/view/product/111"
                },
            }
        }
    }


def ssr_direct_payload() -> dict:
    return {
        "page_config": {
            "components_map": [
                {"component_type": "product_info", "component_data": component_data()}
            ]
        },
        "region_info": {"sale_region": "VN"},
    }


def pdp_h5_payload() -> dict:
    """Shape of the ``/api/shop/pdp_h5/page_data`` response."""
    return {
        "code": 0,
        "message": "success",
        "data": {
            "global_fe_config": {},
            "components_map": [
                {
                    "component_type": "product_detail",
                    "component_name": "product_detail",
                    "fe_config": {},
                    "component_data": flat_component_data(),
                }
            ],
        },
    }


def test_parse_product_dom_shape() -> None:
    parsed = parse_product("111", dom_payload())

    assert parsed["product_id"] == "111"
    assert parsed["title"] == "Test product"
    assert parsed["sold_count"] == 42
    assert parsed["brand_name"] == "Acme"
    assert parsed["images_product"] == ["https://img/1.jpg", "https://img/2.jpg"]
    assert parsed["seller_name"] == "Shop"
    assert parsed["seller_avatar"] == "https://img/logo.jpg"
    assert parsed["seller_product_count"] == 12
    assert parsed["seller_location"] == "VN"
    assert parsed["sku_default"] == "sku-1"
    assert parsed["skus"][0]["price"] == "100.00"
    assert parsed["skus"][0]["stock"] == 7
    assert parsed["product_rating"] == 4.5
    assert parsed["review_count"] == 10
    assert parsed["categories"] == [
        {"level": 1, "category_id": "c1", "category_name": "Cat"}
    ]
    assert parsed["country_code"] == "VN"
    assert parsed["link_product"] == "https://shop.tiktok.com/view/product/111"


def test_parse_product_ssr_direct_shape() -> None:
    parsed = parse_product("222", ssr_direct_payload())
    assert parsed["product_id"] == "111"
    assert parsed["title"] == "Test product"


def test_parse_product_flat_ssr_shape() -> None:
    parsed = parse_product("111", flat_dom_payload())

    assert parsed["product_id"] == "111"
    assert parsed["title"] == "Flat product"
    assert parsed["sold_count"] == 1176
    assert parsed["brand_name"] == "Acme"
    assert parsed["images_product"] == ["https://img/flat.jpg"]
    assert parsed["seller_id"] == "999"
    assert parsed["seller_name"] == "Shop Flat"
    assert parsed["seller_avatar"] == "https://img/flat-logo.jpg"
    assert parsed["seller_product_count"] == "3925"
    assert parsed["sku_default"] == "sku-9"
    assert parsed["skus"] == [
        {
            "sku_id": "sku-9",
            "stock": 9,
            "price": "893874",
            "currency": "VND",
            "discount": None,
            "original_price": None,
        }
    ]
    assert parsed["product_rating"] == 3.6
    assert parsed["review_count"] == 5


def test_find_product_component_reads_the_pdp_h5_api_shape() -> None:
    component = find_product_component(pdp_h5_payload())
    assert component is not None
    assert component["product_info"]["title"] == "Flat product"


def test_parse_product_pdp_h5_shape() -> None:
    parsed = parse_product("111", pdp_h5_payload())

    assert parsed["product_id"] == "111"
    assert parsed["title"] == "Flat product"
    assert parsed["sku_default"] == "sku-9"
    assert parsed["review_count"] == 5


def test_find_product_component_returns_none_without_page_config() -> None:
    assert find_product_component({"loaderData": {}}) is None


def test_parse_product_raises_without_component() -> None:
    with pytest.raises(ProductParseError):
        parse_product("333", {"loaderData": {"other": {}}})


def test_parse_product_raises_when_the_page_reports_an_error() -> None:
    payload = {
        "loaderData": {
            "page": {
                "page_config": {
                    "components_map": [
                        {
                            "component_type": "product_info",
                            "component_data": {
                                "error_code": 99999999,
                                "error_message": "unknown",
                            },
                        }
                    ]
                }
            }
        }
    }
    with pytest.raises(ProductParseError, match="99999999"):
        parse_product("444", payload)


def test_validate_product_payload_returns_the_component() -> None:
    component = validate_product_payload("111", dom_payload())
    assert component["product_info"]["product_model"]["product_id"] == "111"


def test_validate_product_payload_raises_without_a_component() -> None:
    with pytest.raises(ProductParseError, match="no product_info"):
        validate_product_payload("333", {"loaderData": {"other": {}}})


def test_validate_product_payload_raises_on_an_error_stub() -> None:
    payload = {
        "loaderData": {
            "page": {
                "page_config": {
                    "components_map": [
                        {
                            "component_type": "product_info",
                            "component_data": {"error_code": 99999999},
                        }
                    ]
                }
            }
        }
    }
    with pytest.raises(ProductParseError, match="99999999"):
        validate_product_payload("444", payload)


def test_extract_review_items_maps_mobile_shape() -> None:
    component = {
        "product_info": {
            "review_model": {
                "review_items": [
                    {
                        "review": {
                            "rating": 5,
                            "display_text": "Great",
                            "review_timestamp_fmt": "1 Jan, 2026",
                        },
                        "review_user": {"name": "A***B"},
                        "sku_specification": "Default",
                    }
                ]
            }
        }
    }
    reviews = extract_review_items(component)
    assert reviews == [
        {
            "rating": 5,
            "text": "Great",
            "timestamp": "1 Jan, 2026",
            "user": "A***B",
            "sku": "Default",
        }
    ]


def test_deleted_error_code_maps_to_deleted() -> None:
    assert (
        classify_product_error(23002002, "get product detail not exist")
        == STATUS_DELETED
    )


def test_region_message_maps_to_not_available_region() -> None:
    assert (
        classify_product_error(1001, "Product not available in this country or region")
        == STATUS_NOT_AVAILABLE_REGION
    )


def test_unknown_error_stub_maps_to_unavailable() -> None:
    assert classify_product_error(999, "something else") == STATUS_UNAVAILABLE


def test_validate_raises_a_typed_unavailable_error() -> None:
    payload = {
        "data": {
            "components_map": [
                {
                    "component_type": "product_detail",
                    "component_data": {
                        "error_code": 23002002,
                        "error_message": "get product detail not exist",
                    },
                }
            ]
        }
    }

    with pytest.raises(ProductUnavailableError) as info:
        validate_product_payload("111", payload)

    assert info.value.status == STATUS_DELETED
    assert info.value.error_code == 23002002
    assert info.value.error_message == "get product detail not exist"
