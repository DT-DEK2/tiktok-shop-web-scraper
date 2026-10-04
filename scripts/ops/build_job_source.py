#!/usr/bin/env python3
"""Freeze the shared job source: the first N product ids of a local config.

The product job and the review job must run over the same list, so the ids are
frozen once under ``configs/product/`` (runtime data, gitignored) instead of
re-reading the mutable R2 config for every run:

    uv run python scripts/ops/build_job_source.py --config web_v1 --count 500
"""

from __future__ import annotations

import argparse
import sys

from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import yaml  # noqa: E402


def product_ids_from_config(path: Path, count: int) -> list[str]:
    """Return the first ``count`` unique product ids of a product config."""
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    rows = document.get("products") if isinstance(document, dict) else None
    if not isinstance(rows, list):
        raise TypeError(f"{path}: expected a 'products' list")
    ids: list[str] = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("product_url"):
            continue
        product_id = str(row["product_url"]).rstrip("/").split("/")[-1]
        if product_id and product_id not in ids:
            ids.append(product_id)
    return ids[:count]


def main(argv: list[str] | None = None) -> int:
    """Write the frozen source YAML; returns the process exit code."""
    parser = argparse.ArgumentParser(
        prog="uv run python scripts/ops/build_job_source.py",
        description="Freeze the shared product-id source for the job runners",
    )
    parser.add_argument(
        "--config",
        default="web_v1",
        help="local config name (configs/product/<name>.yaml)",
    )
    parser.add_argument(
        "--count", type=int, default=500, help="how many ids to keep, 0 = all"
    )
    parser.add_argument(
        "--dest", default="", help="output YAML (default: configs/product/ids_<n>.yaml)"
    )
    args = parser.parse_args(argv)

    source = REPO_ROOT / "configs" / "product" / f"{args.config}.yaml"
    if not source.is_file():
        print(
            f"[FAIL] {source} is missing; mirror it first with "
            f"'uv run python main.py scrape --config-r2 {args.config} --limit 1'",
            file=sys.stderr,
        )
        return 1
    count = args.count if args.count > 0 else 10**9
    try:
        ids = product_ids_from_config(source, count)
    except (OSError, TypeError, ValueError) as error:
        print(f"[FAIL] {error}", file=sys.stderr)
        return 1
    if not ids:
        print(f"[FAIL] no product id found in {source}", file=sys.stderr)
        return 1
    dest = (
        Path(args.dest)
        if args.dest
        else REPO_ROOT / "configs" / "product" / f"ids_{len(ids)}.yaml"
    )
    dest.write_text(
        yaml.safe_dump({"product_ids": ids}, allow_unicode=True), encoding="utf-8"
    )
    print(f"[source] {len(ids)} ids -> {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
