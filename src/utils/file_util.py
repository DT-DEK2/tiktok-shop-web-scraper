from __future__ import annotations

import csv
import json
import secrets

from datetime import UTC, datetime, timedelta
from enum import Enum
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import aiofiles
import aiohttp
import httpx
import yaml
import yarl

from aiocsv import AsyncDictReader
from bs4 import BeautifulSoup
from httpx import URL
from loguru import logger


MAX_SIZE_OF_FILE = 100 * 1024 * 1024  # 100mb
DOWNLOAD_ATTEMPTS = 5


class FileFormat(str, Enum):
    HTML = "html"
    JSON = "json"
    YAML = "yaml"
    TXT = "txt"
    CSV = "csv"
    JPG = "jpg"


def save_file(data: Any, path: str, file_format: FileFormat) -> None:
    if file_format == FileFormat.HTML:
        with Path(path).open("w") as f:
            f.writelines(data)  # driver.page_source
    elif file_format == FileFormat.JSON:
        with Path(path).open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    elif file_format == FileFormat.TXT:
        with Path(path).open("a", encoding="utf-8") as f:
            f.write(data)
    else:
        raise ValueError(f"Unsupported file format: {file_format}")


async def asave_file(data: Any, path: str, file_format: FileFormat) -> None:
    match file_format:
        case FileFormat.HTML:
            async with aiofiles.open(path, "w") as f:
                await f.writelines(data)  # driver.page_source()
        case FileFormat.JSON:
            async with aiofiles.open(path, "w", encoding="utf-8") as f:
                await f.write(json.dumps(data, ensure_ascii=False))
        case FileFormat.TXT:
            async with aiofiles.open(path, "a", encoding="utf-8") as f:
                await f.write(data)
        case FileFormat.JPG:
            async with aiofiles.open(path, "wb") as f:
                await f.write(data)
        case _:
            raise ValueError(f"Unsupported file format: {file_format}")


def read_file(path: str, file_format: FileFormat) -> Any:
    if file_format == FileFormat.JSON:
        with Path(path).open(encoding="utf-8") as f:
            return json.load(f)
    if file_format == FileFormat.YAML:
        with Path(path).open() as f:
            return yaml.safe_load(f)
    if file_format == FileFormat.HTML:
        with Path(path).open(encoding="utf-8") as f:
            return BeautifulSoup(f.read(), "html.parser")
    if file_format == FileFormat.TXT:
        with Path(path).open() as f:
            return list(csv.DictReader(f, delimiter="\t"))
    if file_format == FileFormat.CSV:
        with Path(path).open() as f:
            return list(csv.DictReader(f))
    raise ValueError(f"Unsupported file format: {file_format}")


async def aread_file(path: str, file_format: FileFormat, **kwargs) -> Any:
    match file_format:
        case FileFormat.JSON:
            async with aiofiles.open(path, encoding="utf-8") as f:
                return json.loads(await f.read())
        case FileFormat.YAML:
            async with aiofiles.open(path) as f:
                return yaml.safe_load(await f.read())
        case FileFormat.HTML:
            async with aiofiles.open(path, encoding="utf-8") as f:
                return BeautifulSoup(await f.read(), "html.parser")
        case FileFormat.TXT | FileFormat.CSV:
            async with aiofiles.open(path) as f:
                return [
                    row
                    async for row in AsyncDictReader(
                        f, delimiter=kwargs.get("delimiter", ",")
                    )
                ]
        case _:
            raise ValueError(f"Unsupported file format: {file_format}")


def chunk_list(
    lst: list[Any], n_chunks: int, mode: str = "contiguous"
) -> list[list[Any]]:
    """
    Split lst into n_chunks using either 'contiguous' or 'round_robin' mode.
    - mode='contiguous': [[1,2,3],[4,5,6],...]
    - mode='round_robin': [[1,4,7],[2,5,8],[3,6,9],...]
    """
    if n_chunks <= 0:
        raise ValueError("n_chunks must be > 0")
    if mode == "contiguous":
        # contiguous chunking
        chunk_size = (len(lst) + n_chunks - 1) // n_chunks  # ceil division
        return [
            lst[i * chunk_size : (i + 1) * chunk_size]
            for i in range(n_chunks)
            if lst[i * chunk_size : (i + 1) * chunk_size]
        ]
    if mode == "round_robin":
        # round robin chunking
        result: list[list[Any]] = [[] for _ in range(n_chunks)]
        for idx, item in enumerate(lst):
            result[idx % n_chunks].append(item)
        return [chunk for chunk in result if chunk]
    raise ValueError("mode must be 'contiguous' or 'round_robin'")


def get_past_weekday_date(target_weekday: int = 0, weeks_ago: int = 0) -> str:
    """Get the date of a specific weekday from a given number of weeks ago.

    Args:
        target_weekday (int): Target day of the week (Monday=0, Sunday=6). Defaults to 0 (Monday).
        weeks_ago (int): How many weeks back to look. Defaults to 0 (most recent past occurrence).

    Returns:
        str: Date of the target weekday in YYYY-MM-DD format.

    Examples:
        target_weekday=0, weeks_ago=0 -> date of the most recent Monday
        target_weekday=3, weeks_ago=0 -> date of the most recent Thursday
        target_weekday=0, weeks_ago=1 -> date of Monday from 2 weeks ago
        If today IS the target weekday, it returns that same day (not 7 days ago).
    """
    current_date = datetime.now(UTC)

    days_since_target_weekday = (
        current_date.weekday() - target_weekday + 7
    ) % 7 + 7 * weeks_ago

    past_weekday_date = current_date - timedelta(days=days_since_target_weekday)

    logger.info(f"Past weekday date: {past_weekday_date.strftime('%Y-%m-%d')}")
    return past_weekday_date.strftime("%Y-%m-%d")


def get_size_in_bytes(data: Any) -> int:
    return len(json.dumps(data, ensure_ascii=False).encode("utf-8"))


def split_data_to_batches(
    data: list[Any], step: int = 1000, max_size_of_file: int = MAX_SIZE_OF_FILE
) -> list[list[Any]]:
    batches_data: list[list[Any]] = []
    prev_i = 0
    size_in_bytes = 0
    for i in range(0, len(data), step):
        size_in_bytes += get_size_in_bytes(data[i : i + step])
        if size_in_bytes >= max_size_of_file or i + step >= len(data):
            batches_data.append(data[prev_i : i + step])
            logger.debug(
                f"size in bytes / no. records: {size_in_bytes} / {len(batches_data[-1])}"
            )
            prev_i = i + step
            size_in_bytes = 0
    return batches_data


def get_random_headers() -> dict[str, str]:
    user_agents = [
        # Chrome (Windows, Mac, Linux, Edge Chromium)
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/17.0 Safari/605.1.15",
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/118.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:120.0) Gecko/20100101 Firefox/120.0",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Edg/120.0.0.0 Safari/537.36",
    ]

    accept_langs = [
        "en-US,en;q=0.9",
        "en-US,en;q=0.9,ko;q=0.8",
        "en-GB,en;q=0.9",
        "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
        "ja,en-US;q=0.9,en;q=0.8",
    ]

    sec_fetch_sites = ["cross-site", "same-site", "same-origin"]

    return {
        "User-Agent": secrets.choice(user_agents),
        "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
        "Accept-Language": secrets.choice(accept_langs),
        "Accept-Encoding": "gzip, deflate, br",
        "DNT": str(secrets.choice([0, 1])),
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "image",
        "Sec-Fetch-Mode": "no-cors",
        "Sec-Fetch-Site": secrets.choice(sec_fetch_sites),
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }


async def adownload_image(url: str, **kwargs) -> bytes:
    raw_url = URL(url)
    headers = get_random_headers()
    if raw_url.host:
        headers["Referer"] = f"{raw_url.scheme}://{raw_url.host}/"

    for retry in range(DOWNLOAD_ATTEMPTS):
        try:
            async with httpx.AsyncClient(
                timeout=5 + 5 * retry,
                follow_redirects=retry != 0,
                verify=retry != 0,
            ) as client:
                response = await client.get(url)
                if response.status_code == HTTPStatus.OK:
                    logger.debug(f"OK - {url}, ({len(response.content) / 1024:.1f} KB)")
                    return response.content
                response.raise_for_status()
        except httpx.HTTPStatusError as e:
            logger.warning(f"HTTP {e.response.status_code} | {url} | retry={retry}")
        except httpx.RequestError as e:
            logger.warning(f"Client Error | {url} | retry={retry} | {e}")
        except TimeoutError:
            logger.warning(f"Timeout | {url} | retry={retry}")
    raise ValueError(f"Out of retry | {url}")


async def adownload_image_aio(url: str, **kwargs) -> bytes:
    url = url.strip()
    raw_url = yarl.URL(unquote(url), encoded=False)
    headers = get_random_headers()
    if raw_url.host:
        headers["Referer"] = f"{raw_url.scheme}://{raw_url.host}/"

    for retry in range(DOWNLOAD_ATTEMPTS):
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    raw_url,
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=5 + 5 * retry),
                    allow_redirects=retry != 0,
                    ssl=retry != 0,
                ) as response:
                    if response.status == HTTPStatus.OK:
                        content = await response.read()
                        logger.debug(f"OK       {url} ({len(content) / 1024:.1f} KB)")
                        return content
                    response.raise_for_status()
                    if response.status >= HTTPStatus.MULTIPLE_CHOICES:
                        logger.warning(f"Redirect | {url} | retry={retry}")
        except aiohttp.ClientResponseError as e:
            logger.warning(f"HTTP {e.status} | {url} | retry={retry}")
        except aiohttp.ClientError as e:
            logger.warning(f"ClientError | {url} | retry={retry} | {e}")
        except TimeoutError:
            logger.warning(f"Timeout | {url} | retry={retry}")
    raise ValueError(f"Out of retry | {url}")
