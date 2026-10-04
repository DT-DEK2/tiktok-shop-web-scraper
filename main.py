"""CLI entry point.

    uv run python main.py scrape  --ids-file configs/product_ids.yaml [--limit N]
    uv run python main.py scrape  --config-r2 <name> [--limit N]
    uv run python main.py capture --url "<product url>" [--seconds 120]

``scrape`` fetches each product through the page's own ``pdp_h5/page_data``
API from a single ``shop.tiktok.com`` tab (``--navigate`` keeps the legacy
per-product page flow) and writes the raw records (plus the page HTML in
navigate mode) under the weekly partition. The review job is a separate run:
``scrape --reviews-only`` collects the comments through
``pdp_h5/get_product_reviews`` (background XHR from the product PDP,
docs/review-scraping.md) without touching the product payloads. At the end of
the batch the raw and review files are folded into size-bounded parts
(``data/merge/product/``, ``data/merge/review/``) and the changed parts are
uploaded to R2 (``s3://<R2_BUCKET_RAW>/product-detail/week=<week>/`` and
``.../product-review/week=<week>/``; ``--no-upload`` skips the upload).
Product ids come from a YAML file, a local product config YAML, or a config
fetched from R2 (``configs/product/<name>.yaml``, ADR-009); the sources are
unioned. ``capture`` records XHR/fetch responses for endpoint discovery. Both
commands attach to the live browser kept by ``notebooks/login.ipynb`` when one
is registered (``browser_data/live_browser.json``); ``--no-attach`` forces a
fresh Chrome (ADR-011).
"""

from __future__ import annotations

import argparse

from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from dotenv import load_dotenv
from loguru import logger

from src.scraper.common.capture import NetworkCapture
from src.scraper.common.live_session import load_live_browser
from src.scraper.common.merge import (
    PRODUCT_DATASET,
    REVIEW_DATASET,
    MergeError,
    merge_and_upload,
)
from src.scraper.common.pipeline import ScrapeResult, load_product_ids, run_scrape
from src.scraper.product.product import ProductScraper
from src.scraper.product.product_config import fetch_product_config, load_product_config
from src.scraper.review.reviews import ReviewScraper
from src.settings import settings
from src.utils.browser.session import CDPBrowser
from src.utils.r2 import R2Error, client_from_settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="TikTok Shop web scraper (real Chrome over CDP)."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    scrape = subparsers.add_parser("scrape", help="scrape product detail pages")
    scrape.add_argument(
        "--ids-file",
        default=None,
        help="YAML product ids (default: configs/product_ids.yaml when neither "
        "--config-file nor --config-r2 is given)",
    )
    scrape.add_argument(
        "--config-file",
        default="",
        help="local product config YAML (configs/product/<name>.yaml)",
    )
    scrape.add_argument(
        "--config-r2",
        default="",
        help="fetch product config <name> from R2 (configs/product/<name>.yaml)",
    )
    scrape.add_argument(
        "--product-id", action="append", default=[], help="repeatable product id"
    )
    scrape.add_argument("--limit", type=int, default=0, help="max products, 0 = all")
    scrape.add_argument("--no-proxy", action="store_true", help="ignore PROXY_URL")
    scrape.add_argument("--no-skip", action="store_true", help="re-scrape existing")
    scrape.add_argument(
        "--navigate",
        action="store_true",
        help="legacy flow: navigate to each product page instead of the pdp_h5 fetch",
    )
    scrape.add_argument(
        "--reviews-only",
        action="store_true",
        help="only collect reviews for the selected products, skipping the product fetch",
    )
    scrape.add_argument(
        "--reviews-max-pages",
        type=int,
        default=0,
        help="max review pages per product, 0 = all pages",
    )
    scrape.add_argument(
        "--no-upload",
        action="store_true",
        help="merge raw files but do not upload the parts to R2",
    )
    scrape.add_argument(
        "--no-attach",
        action="store_true",
        help="launch a new Chrome instead of attaching to the live notebook browser",
    )

    capture = subparsers.add_parser(
        "capture", help="record XHR/fetch responses for endpoint discovery"
    )
    capture.add_argument("--url", required=True)
    capture.add_argument("--seconds", type=float, default=60.0)
    capture.add_argument(
        "--markers", default="", help="comma-separated URL substrings to keep"
    )
    capture.add_argument(
        "--output", default="", help="capture folder name under <DATA_DIR>/capture"
    )
    capture.add_argument("--no-proxy", action="store_true")
    capture.add_argument(
        "--no-attach",
        action="store_true",
        help="launch a new Chrome instead of attaching to the live notebook browser",
    )
    return parser


def _browser(*, no_proxy: bool, attach: bool = True, browser_id: int = 0) -> CDPBrowser:
    """Return the browser session; attach to the live one when available."""
    if attach:
        live = load_live_browser(settings.profile_dir)
        if live is not None:
            if no_proxy:
                logger.warning(
                    "[attach] --no-proxy ignored: the live browser keeps its proxy"
                )
            logger.info(f"[attach] live browser on CDP port {live.cdp_port}")
            return CDPBrowser(
                attach_port=live.cdp_port,
                page_timeout=settings.page_timeout,
            )
    return CDPBrowser(
        browser_id=browser_id,
        proxy_url="" if no_proxy else settings.proxy_url,
        proxy_protocol=settings.proxy_protocol,
        profile_dir=settings.profile_dir,
        headless=settings.headless,
        keep_profile=settings.keep_profile,
        block_images=settings.block_images,
        chrome_path=settings.chrome_path,
        page_timeout=settings.page_timeout,
    )


def _collect_product_ids(args: argparse.Namespace) -> list[str]:
    product_ids = list(args.product_id)
    config_sources = bool(args.config_file or args.config_r2)
    # The sample YAML file is a fallback only: a run on a fetched config must
    # not be polluted by the stale id it ships with (ADR-009).
    ids_file = args.ids_file
    if ids_file is None and not config_sources:
        ids_file = "configs/product_ids.yaml"
    if ids_file:
        path = Path(ids_file)
        if path.is_file():
            product_ids.extend(load_product_ids(path))
        elif not product_ids and not config_sources:
            raise ValueError(f"no product ids: pass --product-id or provide {ids_file}")
    if args.config_file:
        product_ids.extend(load_product_config(Path(args.config_file)))
    if args.config_r2:
        config_path = fetch_product_config(args.config_r2)
        logger.info(f"[config] fetched product config: {config_path}")
        product_ids.extend(load_product_config(config_path))
    product_ids = list(dict.fromkeys(product_ids))
    if args.limit > 0:
        product_ids = product_ids[: args.limit]
    return product_ids


def _merge_batch(*, no_upload: bool) -> bool:
    """Merge the week's raw and review files and upload the changed parts.

    Missing R2 credentials only skip the upload (the merges still land under
    ``data/merge*``), so an offline run keeps working.
    """
    client = None
    if not no_upload:
        try:
            client = client_from_settings(settings)
        except R2Error as exc:
            logger.warning(f"[merge] upload skipped: {exc}")
    ok = True
    for dataset in (PRODUCT_DATASET, REVIEW_DATASET):
        try:
            report = merge_and_upload(
                data_dir=settings.data_dir,
                max_size_bytes=settings.merge_max_size_mb * 1024 * 1024,
                max_files=settings.merge_max_files,
                client=client,
                bucket=settings.r2_bucket_raw,
                dataset=dataset,
            )
        except (OSError, MergeError, R2Error) as exc:
            logger.error(f"[FAIL] merge/upload {dataset.r2_prefix}: {exc}")
            ok = False
            continue
        logger.info(
            f"[merge] {dataset.r2_prefix} {report.partition}: "
            f"{len(report.merged_files)} source file(s), "
            f"{report.records_added} record(s) -> {len(report.parts_written)} part(s), "
            f"{len(report.parts_uploaded)} uploaded"
        )
    return ok


def cmd_scrape(args: argparse.Namespace) -> int:
    try:
        product_ids = _collect_product_ids(args)
    except (ValueError, OSError, R2Error) as exc:
        logger.error(f"[FAIL] {exc}")
        return 2
    if not product_ids:
        logger.error("[FAIL] product id list is empty")
        return 2

    logger.info(f"[start] scraping {len(product_ids)} product(s)")
    # The review job owns a dedicated, non-attached profile: reviews need no
    # login, and a logged-in profile is hard-gated by TikTok (ADR-018).
    with _browser(
        no_proxy=args.no_proxy,
        attach=not args.no_attach and not args.reviews_only,
        browser_id=settings.review_browser_id if args.reviews_only else 0,
    ) as browser:
        # Two separate jobs: the product scan is product-only, the review job is
        # the explicit --reviews-only run (docs/decisions/ADR-017).
        scraper = None
        review_scraper = None
        if args.reviews_only:
            review_scraper = ReviewScraper(
                browser,
                region=settings.product_region,
                locale=settings.product_locale,
                data_dir=settings.data_dir,
                page_size=settings.review_page_size,
                delay_min=settings.review_delay_min,
                delay_max=settings.review_delay_max,
                captcha_attempts=settings.captcha_max_attempts,
                max_pages=args.reviews_max_pages,
                max_retries=settings.review_max_retries,
                backoff_seconds=settings.review_backoff_seconds,
                page_timeout=settings.page_timeout,
                change_ip_url=settings.proxy_change_ip_url,
                gate_cycles=settings.review_gate_cycles,
            )
        else:
            scraper = ProductScraper(
                browser,
                region=settings.product_region,
                locale=settings.product_locale,
                page_timeout=settings.page_timeout,
                captcha_attempts=settings.captcha_max_attempts,
                navigate=args.navigate,
            )
        results: list[ScrapeResult] = run_scrape(
            product_ids,
            browser=browser,
            scraper=scraper,
            data_dir=settings.data_dir,
            review_scraper=review_scraper,
            reviews_only=args.reviews_only,
            max_retries=settings.max_retries,
            delay_min=settings.request_delay_min,
            delay_max=settings.request_delay_max,
            rotate_every=settings.proxy_rotate_every,
            skip_existing=not args.no_skip,
        )

    counts = Counter(
        result.status or ("ok" if result.ok else "failed") for result in results
    )
    reviews_ok = sum(1 for result in results if result.reviews_path is not None)
    blocked = any(result.blocked for result in results)
    summary = ", ".join(f"{name}={count}" for name, count in sorted(counts.items()))
    message = (
        f"[DONE] {len(results)} product(s): {summary}; {reviews_ok} review file(s)"
    )
    if blocked:
        message += " (blocked by risk control; rerun later)"
    logger.info(message)

    if not _merge_batch(no_upload=args.no_upload):
        return 1
    # Terminal failures (deleted/unavailable) are data, not run failures: only
    # a risk-control block asks for a rerun.
    return 1 if blocked else 0


def cmd_capture(args: argparse.Namespace) -> int:
    markers = tuple(part.strip() for part in args.markers.split(",") if part.strip())
    stamp = args.output or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    with _browser(no_proxy=args.no_proxy, attach=not args.no_attach) as browser:
        capture = NetworkCapture(
            browser, data_dir=settings.data_dir, url_markers=markers, stamp=stamp
        )
        capture.start()
        try:
            browser.navigate(args.url, wait_load=False)
            logger.info(
                f"[capture] scroll the Chrome window for {args.seconds:.0f}s "
                "(reviews/comments) to record the endpoint"
            )
            capture.run(args.seconds)
        finally:
            capture.stop()
        path = capture.save()
    logger.info(f"[DONE] capture saved: {path}")
    return 0


def main() -> int:
    load_dotenv()
    args = build_parser().parse_args()
    if args.command == "scrape":
        return cmd_scrape(args)
    if args.command == "capture":
        return cmd_capture(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
