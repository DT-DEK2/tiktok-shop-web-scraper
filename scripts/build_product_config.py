#!/usr/bin/env python3
"""Build the product task config from silver search items and publish it to R2.

Product configs are data (ADR-009). This is the writer side of the contract: it
rolls the product-card sections (``section_type = '4'``) of the silver search
items into the ``(keyword, product_url)`` YAML list the scraper expects and
uploads it to ``tiktok-silver/configs/product/<name>.yaml``. The scraper then
mirrors it with ``main.py scrape --config-r2 <name>``.

    uv run python scripts/build_product_config.py --name web_v1 --dry-run
    uv run python scripts/build_product_config.py --name web_v1

DuckDB reads the Parquet directly over the R2 S3 endpoint (httpfs); the local
mirror written under ``configs/product/`` is what gets uploaded, so the
published object is byte-for-byte the file that was validated.
"""

from __future__ import annotations

import argparse
import sys

from pathlib import Path


# `python scripts/build_product_config.py` puts `scripts/` on sys.path, not the
# repo root, so `src` is not importable without this bootstrap.
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import duckdb  # noqa: E402
import yaml  # noqa: E402

from src.scraper.common.storage import save_text_atomic  # noqa: E402
from src.scraper.product.product_config import (  # noqa: E402
    CONFIG_DIR,
    CONFIG_SUFFIX,
    NAME_RE,
    ProductConfigError,
    load_product_config,
)
from src.settings import settings  # noqa: E402
from src.utils.r2 import (  # noqa: E402
    R2Error,
    client_from_settings,
    object_size,
    upload_object,
)


DEFAULT_SOURCE_URI = "s3://tiktok-silver/silver/tiktok_shop_search/items/**/*.parquet"

# One row per (keyword, product_url) seen in a product-card section
# (`section_type = '4'`); the scraper reads product_url, keyword is provenance.
PRODUCT_CONFIG_SQL = """
SELECT DISTINCT keyword, product_url
FROM read_parquet('{source_uri}',
                  hive_partitioning = true,
                  hive_types = {{'day': 'DATE'}},
                  union_by_name = true)
WHERE section_type = '4'
  AND product_url IS NOT NULL
ORDER BY keyword, product_url
"""


class BuildError(RuntimeError):
    """The builder cannot produce or publish the config."""


def connect_r2() -> duckdb.DuckDBPyConnection:
    """DuckDB connection with httpfs loaded and the R2 S3 settings applied."""
    connection = duckdb.connect()
    try:
        connection.execute("LOAD httpfs")
    except duckdb.Error:
        # A fresh DuckDB has no httpfs yet; fetch it from the extension repo.
        try:
            connection.execute("INSTALL httpfs")
            connection.execute("LOAD httpfs")
        except duckdb.Error as error:
            message = f"cannot load the DuckDB httpfs extension: {error}"
            raise BuildError(message) from error
    secret = settings.r2_secret_access_key.get_secret_value()
    missing = [
        name
        for name, value in (
            ("R2_ACCOUNT_ID", settings.r2_account_id),
            ("R2_ACCESS_KEY_ID", settings.r2_access_key_id),
            ("R2_SECRET_ACCESS_KEY", secret),
        )
        if not value
    ]
    if missing:
        message = f"missing {' / '.join(missing)} (see .env.example)"
        raise BuildError(message)
    endpoint = f"{settings.r2_account_id}.r2.cloudflarestorage.com"
    connection.execute(f"SET s3_endpoint='{endpoint}'")
    connection.execute(f"SET s3_access_key_id='{settings.r2_access_key_id}'")
    connection.execute(f"SET s3_secret_access_key='{secret}'")
    connection.execute(f"SET s3_region='{settings.r2_region}'")
    connection.execute("SET s3_url_style='path'")
    return connection


def _run_build(name: str, source_uri: str, dest: Path, *, dry_run: bool) -> None:
    """Do the work; raise ``BuildError`` instead of returning a code."""
    connection = connect_r2()
    sql = PRODUCT_CONFIG_SQL.format(source_uri=source_uri)
    try:
        rows = connection.sql(sql).fetchall()
    except duckdb.Error as error:
        message = f"the product roll-up failed: {error}"
        raise BuildError(message) from error
    total = len(rows)
    print(f"[INFO] {source_uri}: {total} (keyword, product_url) row(s)")
    if total == 0:
        raise BuildError("the roll-up found no product card; nothing published")
    bucket = settings.r2_bucket_silver
    key = f"configs/product/{name}{CONFIG_SUFFIX}"
    if dry_run:
        print(f"[DRY-RUN] would mirror {dest} and upload s3://{bucket}/{key}")
        return

    records = [
        {"keyword": keyword, "product_url": str(product_url)}
        for keyword, product_url in rows
    ]
    text = yaml.safe_dump(
        {"products": records}, allow_unicode=True, sort_keys=False, width=4096
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        save_text_atomic(dest, text)
        ids = load_product_config(dest)
    except (OSError, ProductConfigError) as error:
        message = f"cannot write a valid config to {dest}: {error}"
        raise BuildError(message) from error

    try:
        client = client_from_settings(settings)
        size = upload_object(bucket=bucket, key=key, path=dest, client=client)
        remote = object_size(bucket=bucket, key=key, client=client)
    except R2Error as error:
        raise BuildError(str(error)) from error
    if remote != size:
        message = f"s3://{bucket}/{key} holds {remote} bytes, expected {size}"
        raise BuildError(message)
    print(f"[OK] published {len(records)} row(s) / {len(ids)} product(s)")
    print(
        f"[REPORT] config={name} rows={len(records)} products={len(ids)} source={source_uri}"
    )


def build(name: str, source_uri: str, dest: Path, *, dry_run: bool) -> int:
    """Roll up, mirror, upload and verify one product config."""
    try:
        _run_build(name, source_uri, dest, dry_run=dry_run)
    except BuildError as error:
        print(f"[FAIL] {error}", file=sys.stderr)
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    """CLI flags for the product config builder."""
    parser = argparse.ArgumentParser(
        prog="uv run python scripts/build_product_config.py",
        description="Roll the silver search items up into the R2 product config",
    )
    parser.add_argument(
        "--name", default="web_v1", help="config name (slug, e.g. web_v1)"
    )
    parser.add_argument(
        "--source-uri",
        default=DEFAULT_SOURCE_URI,
        help="silver Parquet glob (default: the search job's R2 table)",
    )
    parser.add_argument(
        "--dest",
        default="",
        help="local mirror (default: configs/product/<name>.yaml)",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="count only, write nothing"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point; returns the process exit code."""
    args = build_parser().parse_args(argv)
    name = str(args.name).strip()
    if not NAME_RE.match(name):
        message = f"--name '{name}' is not a slug (^[a-z0-9][a-z0-9_-]*$)"
        print(f"[FAIL] {message}", file=sys.stderr)
        return 2
    dest = Path(args.dest) if args.dest else CONFIG_DIR / f"{name}{CONFIG_SUFFIX}"
    return build(name, str(args.source_uri), dest, dry_run=bool(args.dry_run))


if __name__ == "__main__":
    raise SystemExit(main())
