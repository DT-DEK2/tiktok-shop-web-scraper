"""Offline tests for the product config loader and the R2 download glue."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
import yaml

from src.scraper.product.product_config import (
    ProductConfigError,
    extract_product_id,
    fetch_product_config,
    load_product_config,
)
from src.utils.r2 import R2Error, fetch_object
from tests.r2_fakes import FakeClient


if TYPE_CHECKING:
    from pathlib import Path


def write_config(path: Path, records: list[object]) -> Path:
    path.write_text(
        yaml.safe_dump({"products": records}, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return path


def encode_config(records: list[object]) -> bytes:
    return yaml.safe_dump(
        {"products": records}, allow_unicode=True, sort_keys=False
    ).encode("utf-8")


def test_extract_product_id_handles_both_urls() -> None:
    assert extract_product_id("https://shop.tiktok.com/vn/pdp/111") == "111"
    assert (
        extract_product_id("https://shop.tiktok.com/view/product/222?region=VN")
        == "222"
    )
    assert extract_product_id("https://shop.tiktok.com/shop/123") is None


def test_load_product_config_returns_ids_in_order_and_dedupes(
    tmp_path: Path,
) -> None:
    path = write_config(
        tmp_path / "web_v1.yaml",
        [
            {"keyword": "sữa bột", "product_url": "https://shop.tiktok.com/vn/pdp/222"},
            {
                "keyword": "sữa bột",
                "product_url": "https://shop.tiktok.com/view/product/111",
            },
            {
                "keyword": "sữa cho bé",
                "product_url": "https://shop.tiktok.com/vn/pdp/222",
            },
        ],
    )
    assert load_product_config(path) == ["222", "111"]


def test_load_product_config_accepts_a_top_level_list(tmp_path: Path) -> None:
    path = tmp_path / "web_v1.yaml"
    path.write_text(
        yaml.safe_dump([{"product_url": "https://shop.tiktok.com/vn/pdp/1"}]),
        encoding="utf-8",
    )
    assert load_product_config(path) == ["1"]


def test_load_product_config_rejects_invalid_yaml(tmp_path: Path) -> None:
    path = tmp_path / "web_v1.yaml"
    path.write_text("products: [unclosed", encoding="utf-8")
    with pytest.raises(ProductConfigError, match="not YAML"):
        load_product_config(path)


def test_load_product_config_rejects_empty_and_non_list(tmp_path: Path) -> None:
    path = tmp_path / "web_v1.yaml"
    path.write_text("products: []\n", encoding="utf-8")
    with pytest.raises(ProductConfigError, match="non-empty 'products' list"):
        load_product_config(path)
    path.write_text("other: 1\n", encoding="utf-8")
    with pytest.raises(ProductConfigError, match="non-empty 'products' list"):
        load_product_config(path)


def test_load_product_config_rejects_record_without_url(tmp_path: Path) -> None:
    path = write_config(tmp_path / "web_v1.yaml", [{"keyword": "milk"}])
    with pytest.raises(ProductConfigError, match="record 1 has no product_url"):
        load_product_config(path)
    path = write_config(tmp_path / "web_v1.yaml", ["173"])
    with pytest.raises(ProductConfigError, match="record 1 is not a mapping"):
        load_product_config(path)


def test_load_product_config_rejects_url_without_product_id(tmp_path: Path) -> None:
    path = write_config(
        tmp_path / "web_v1.yaml",
        [{"product_url": "https://shop.tiktok.com/shop/1"}],
    )
    with pytest.raises(ProductConfigError, match="has no product id"):
        load_product_config(path)


def test_fetch_object_writes_the_body_atomically(tmp_path: Path) -> None:
    dest = tmp_path / "nested" / "web_v1.yaml"
    client = FakeClient({("bucket", "key"): b"products: []"})
    assert fetch_object(bucket="bucket", key="key", dest=dest, client=client) == dest
    assert dest.read_bytes() == b"products: []"
    assert list(dest.parent.glob(".*.tmp")) == []


def test_fetch_object_reports_missing_and_empty_objects(tmp_path: Path) -> None:
    with pytest.raises(R2Error, match="cannot read"):
        fetch_object(bucket="b", key="k", dest=tmp_path / "x.yaml", client=FakeClient())
    with pytest.raises(R2Error, match="is empty"):
        fetch_object(
            bucket="b",
            key="k",
            dest=tmp_path / "x.yaml",
            client=FakeClient({("b", "k"): b""}),
        )


def test_fetch_product_config_downloads_and_validates(tmp_path: Path) -> None:
    client = FakeClient(
        {
            ("tiktok-silver", "configs/product/web_v1.yaml"): encode_config(
                [
                    {
                        "keyword": "sữa bột",
                        "product_url": "https://shop.tiktok.com/view/product/173",
                    }
                ]
            )
        }
    )
    path = fetch_product_config("web_v1", dest_dir=tmp_path, client=client)
    assert path == tmp_path / "web_v1.yaml"
    assert load_product_config(path) == ["173"]


def test_fetch_product_config_rejects_a_bad_name(tmp_path: Path) -> None:
    with pytest.raises(ProductConfigError, match="is not a slug"):
        fetch_product_config("Web V1", dest_dir=tmp_path, client=FakeClient())


def test_fetch_product_config_rejects_a_non_config_object(tmp_path: Path) -> None:
    client = FakeClient({("tiktok-silver", "configs/product/web_v1.yaml"): b"other: 1"})
    with pytest.raises(ProductConfigError, match="non-empty 'products' list"):
        fetch_product_config("web_v1", dest_dir=tmp_path, client=client)
    assert (tmp_path / "web_v1.yaml").exists()
