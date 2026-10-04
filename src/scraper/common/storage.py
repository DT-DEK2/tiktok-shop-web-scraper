"""Atomic writes and the weekly data layout.

Layout (mirrors the dataexpress job's Monday partition; ``<task>`` is
``product`` or ``review``):

    <data_dir>/raw/product/<week>/<product_id>.json  # PDP payload as captured
    <data_dir>/raw/review/<week>/<product_id>.json   # all reviews, newest first
    <data_dir>/merge/product/<week>/part-NNNNN.json  # size-bounded raw merge
    <data_dir>/merge/review/<week>/part-NNNNN.json   # size-bounded review merge
    <data_dir>/merge/product/<week>/manifest.json    # merge state (local only)
    <data_dir>/html/product/<week>/<product_id>.html # rendered page, for debugging
    <data_dir>/capture/<timestamp>/capture.json      # endpoint-discovery traffic
"""

from __future__ import annotations

import json
import os
import tempfile

from pathlib import Path
from typing import Any

from src.utils.file_util import get_past_weekday_date


def week_partition() -> str:
    """Monday of the current week, ``YYYY-MM-DD``."""
    return get_past_weekday_date(target_weekday=0)


def raw_dir(data_dir: str, task: str = "product", partition: str | None = None) -> Path:
    """Directory holding one task's source files for the week."""
    return Path(data_dir) / "raw" / task / (partition or week_partition())


def raw_path(
    data_dir: str,
    product_id: str,
    partition: str | None = None,
    *,
    task: str = "product",
) -> Path:
    return raw_dir(data_dir, task, partition) / f"{product_id}.json"


def reviews_path(data_dir: str, product_id: str, partition: str | None = None) -> Path:
    """Aggregated review file: ``{metadata..., reviews: [...]}`` newest first."""
    return raw_path(data_dir, product_id, partition, task="review")


def merge_dir(
    data_dir: str, partition: str | None = None, *, task: str = "product"
) -> Path:
    return Path(data_dir) / "merge" / task / (partition or week_partition())


def merge_part_path(
    data_dir: str,
    part: int,
    partition: str | None = None,
    *,
    task: str = "product",
) -> Path:
    return merge_dir(data_dir, partition, task=task) / f"part-{part:05d}.json"


def merge_manifest_path(
    data_dir: str, partition: str | None = None, *, task: str = "product"
) -> Path:
    return merge_dir(data_dir, partition, task=task) / "manifest.json"


def html_path(data_dir: str, product_id: str, partition: str | None = None) -> Path:
    return (
        Path(data_dir)
        / "html"
        / "product"
        / (partition or week_partition())
        / f"{product_id}.html"
    )


def capture_dir(data_dir: str, stamp: str) -> Path:
    return Path(data_dir) / "capture" / stamp


def save_json_atomic(path: Path, data: Any, *, compact: bool = False) -> None:
    """Write JSON through a temp file + replace so reruns never see half a file.

    ``compact=True`` drops the separator whitespace (``{"a":1}`` instead of
    ``{"a": 1}``); the merge parts and manifest are written that way.
    """
    separators = (",", ":") if compact else None
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, separators=separators)
        temp_path.replace(path)
    except (OSError, TypeError, ValueError):
        temp_path.unlink(missing_ok=True)
        raise


def save_text_atomic(path: Path, text: str) -> None:
    """Write text through a temp file + replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(text)
        temp_path.replace(path)
    except (OSError, TypeError, ValueError):
        temp_path.unlink(missing_ok=True)
        raise
