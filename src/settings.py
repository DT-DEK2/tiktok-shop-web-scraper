import sys

from loguru import logger
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from src.consts import LogLevel, ProxyProtocol


class Settings(BaseSettings):
    log_level: LogLevel = LogLevel.INFO

    # Storage
    data_dir: str = "data"
    profile_dir: str = "browser_data"

    # Chrome / CDP (see src/utils/browser)
    chrome_path: str = ""  # empty -> auto-detect
    headless: bool = False
    keep_profile: bool = True
    block_images: bool = False

    # Proxy middleware (empty proxy_url -> direct connection)
    proxy_url: str = ""  # ip:port | ip:port:user:pass | http://user:pass@ip:port
    proxy_protocol: ProxyProtocol = ProxyProtocol.HTTP
    proxy_rotate_every: int = 100  # products per Chrome/proxy session
    # ZingProxy change-ip URL used when the review gate bans the session
    # (ADR-018); empty disables IP rotation. Needs the live Chrome for the
    # Cloudflare clearance, so it works while attached (ADR-011).
    proxy_change_ip_url: str = ""

    # R2 (Cloudflare, S3-compatible): product task configs live in
    # s3://<bucket>/configs/product/<name>.json (ADR-009). Empty credentials
    # disable --config-r2 and the merge upload; --ids-file and --config-file
    # still work without R2.
    r2_account_id: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: SecretStr = SecretStr("")
    r2_bucket_silver: str = "tiktok-silver"
    r2_bucket_raw: str = "tiktok-raw"
    r2_region: str = "us-east-1"

    # Merge (src/scraper/merge.py): a raw part is closed when it reaches one of
    # these; the last part stays open and the next batch continues it.
    merge_max_size_mb: int = 100
    merge_max_files: int = 100

    # Scraper
    product_region: str = "VN"
    product_locale: str = "en"
    request_delay_min: float = 0.5
    request_delay_max: float = 2.0
    max_retries: int = 3
    page_timeout: int = 30

    # Captcha solver (ADR-010): attempts per challenge before the batch stops;
    # 0 keeps the stop-on-captcha behavior.
    captcha_max_attempts: int = 3

    # Reviews/comments (docs/review-scraping.md): used by the separate
    # ``scrape --reviews-only`` job. Fetched in the background from the product
    # PDP tab, newest first; a rerun stops at the stored time watermark. A
    # verification gate (code 10000/100000) renews the session (captcha or IP
    # rotation) up to REVIEW_GATE_CYCLES per page, then stops the batch.
    review_page_size: int = 100
    # Pages are fetched back-to-back inside the ~10s verification window, so the
    # per-page delay stays tiny; pacing between products is REQUEST_DELAY_*.
    review_delay_min: float = 0.2
    review_delay_max: float = 0.5
    review_max_retries: int = 3
    review_backoff_seconds: float = 5.0
    review_gate_cycles: int = 30
    # Dedicated Chrome profile for the review job: reviews need no login and a
    # logged-in profile is hard-gated by TikTok (ADR-018).
    review_browser_id: int = 8

    # works for both lowercase & uppercase
    # cli_parse_args is off on purpose: the argparse subcommands in main.py own
    # the CLI (ADR-008). Settings reads .env + environment only.
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


# Importing this module configures loguru and writes tiktok_shop_web.log (side
# effect, same contract as repo-template). Errors also stay on stderr so a CLI
# run is observable; e.g. python main.py scrape --limit 5
settings = Settings()
logger.remove()
logger.add(sys.stderr, level=settings.log_level)
logger.add("tiktok_shop_web.log", level=settings.log_level)

logger.info(f"Settings: {settings}")
logger.debug(f"Settings: {settings}")
