"""Product task configs: YAML files published to R2 under ``configs/product/``.

Schema (ADR-009): a non-empty ``products`` list, one record per
``(keyword, product_url)`` pair rolled up from the silver search items where
``section_type = '4'`` (product-card sections). The scraper reads
``product_url`` and extracts the product id; ``keyword`` is provenance:

    products:
      - keyword: "sữa bột"
        product_url: "https://shop.tiktok.com/view/product/1732501900036507273"
      - keyword: "sữa cho bé"
        product_url: "https://shop.tiktok.com/vn/pdp/1734101703355892843"

The R2 object is mirrored to ``configs/product/<name>.yaml`` (gitignored) so a
fetched config can be replayed offline with ``--config-file``.
"""

from __future__ import annotations

import re

from pathlib import Path
from typing import Any

import yaml

from loguru import logger

from src.utils.r2 import (
    DEFAULT_BUCKET_SILVER,
    client_from_settings,
    fetch_object,
)


TASK = "product"
CONFIG_DIR = Path("configs") / TASK
CONFIG_KEY_TEMPLATE = "configs/{task}/{name}.yaml"
CONFIG_SUFFIX = ".yaml"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
PRODUCT_ID_RE = re.compile(r"/(?:pdp|product)/(\d+)")


class ProductConfigError(ValueError):
    """A product config is missing, malformed or empty."""


def extract_product_id(product_url: str) -> str | None:
    """Product id inside a shop URL (``/pdp/<id>`` or ``/view/product/<id>``)."""
    match = PRODUCT_ID_RE.search(product_url)
    return match.group(1) if match else None


def load_product_config(path: Path) -> list[str]:
    """Read a product config and return its deduplicated product ids.

    Raises:
        ProductConfigError: the file is not YAML, has no non-empty ``products``
            list, or a record has no ``product_url`` with a product id.
    """
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise ProductConfigError(f"{path}: not YAML: {error}") from error
    if isinstance(raw, dict):
        raw = raw.get("products", [])
    if not isinstance(raw, list) or not raw:
        raise ProductConfigError(f"{path}: expected a non-empty 'products' list")
    ids: list[str] = []
    for index, record in enumerate(raw, start=1):
        if not isinstance(record, dict):
            raise ProductConfigError(f"{path}: record {index} is not a mapping")
        url = str(record.get("product_url", "")).strip()
        if not url:
            raise ProductConfigError(f"{path}: record {index} has no product_url")
        product_id = extract_product_id(url)
        if not product_id:
            raise ProductConfigError(
                f"{path}: record {index} product_url has no product id: {url}"
            )
        if product_id not in ids:
            ids.append(product_id)
    return ids


def fetch_product_config(
    name: str,
    *,
    dest_dir: Path = CONFIG_DIR,
    bucket: str = "",
    client: Any | None = None,
) -> Path:
    """Download ``configs/product/<name>.yaml`` from R2 into ``dest_dir``.

    ``client`` is injectable for tests; production builds the client from the
    ``R2_*`` keys in ``.env`` and validates the downloaded file before returning.
    """
    name = name.strip()
    if not NAME_RE.match(name):
        raise ProductConfigError(f"'{name}' is not a slug (^[a-z0-9][a-z0-9_-]*$)")
    if client is None:
        from src.settings import settings  # noqa: PLC0415

        client = client_from_settings(settings)
        bucket = bucket or settings.r2_bucket_silver
    bucket = bucket or DEFAULT_BUCKET_SILVER
    key = CONFIG_KEY_TEMPLATE.format(task=TASK, name=name)
    dest = dest_dir / f"{name}{CONFIG_SUFFIX}"
    fetch_object(bucket=bucket, key=key, dest=dest, client=client)
    ids = load_product_config(dest)
    logger.info(f"[config] {key}: {len(ids)} product(s)")
    return dest
