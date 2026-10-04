"""Merge raw and review files into size-bounded parts and publish them to R2.

Two datasets share the same machinery: the product task (``raw/product`` ->
``merge/product`` -> ``product-detail/``) and the review task (``raw/review``
-> ``merge/review`` -> ``product-review/``). The scrape CLI writes the source
files under ``data/raw/<task>/<week>/``; this module folds them into
compact-JSON parts under ``data/merge/<task>/<week>/``:

    data/merge/product/<week>/part-00001.json  # metadata + records, compact JSON
    data/merge/review/<week>/part-00001.json   # same format, one record per product
    data/merge/<task>/<week>/manifest.json     # merge state (local only)

A part collects records until it reaches ``max_size_bytes`` or ``max_files``
source files; the last part stays open and the next batch keeps filling it, so a
batch never leaves an undersized part behind when the next batch can top it up.
Only the parts that changed are uploaded, to
``s3://<bucket>/<prefix>/week=<week>/part-NNNNN.json``; the uploaded size is
verified with ``head_object`` and recorded in the manifest, so a failed upload
is retried by the next run instead of being silently lost.
"""

from __future__ import annotations

import json

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from loguru import logger

from src.scraper.common.storage import (
    merge_manifest_path,
    merge_part_path,
    raw_dir,
    save_json_atomic,
    save_text_atomic,
    week_partition,
)
from src.utils.r2 import R2Error, object_size, upload_object


if TYPE_CHECKING:
    from pathlib import Path


DEFAULT_MAX_SIZE_BYTES = 100 * 1024 * 1024
DEFAULT_MAX_FILES = 100
DEFAULT_BUCKET = "tiktok-raw"
R2_PREFIX = "product-detail"
COMPACT_SEPARATORS = (",", ":")


class MergeError(RuntimeError):
    """A raw file or the merge state cannot be read or is inconsistent."""


@dataclass(frozen=True)
class MergeDataset:
    """One merge pipeline: task name (``product``/``review``) and R2 prefix."""

    task: str
    r2_prefix: str


PRODUCT_DATASET = MergeDataset("product", R2_PREFIX)
REVIEW_DATASET = MergeDataset("review", "product-review")


@dataclass
class MergeReport:
    """What one merge/upload pass did."""

    partition: str
    merged_files: list[str] = field(default_factory=list)
    records_added: int = 0
    parts_written: list[Path] = field(default_factory=list)
    parts_uploaded: list[str] = field(default_factory=list)


def r2_key(partition: str, filename: str, prefix: str = R2_PREFIX) -> str:
    """Object key of a merged part: ``<prefix>/week=<week>/<file>``."""
    return f"{prefix}/week={partition}/{filename}"


def merge_raw_files(
    data_dir: str,
    *,
    partition: str | None = None,
    max_size_bytes: int = DEFAULT_MAX_SIZE_BYTES,
    max_files: int = DEFAULT_MAX_FILES,
    dataset: MergeDataset = PRODUCT_DATASET,
) -> MergeReport:
    """Fold the source files not merged yet into parts, continuing the open part.

    A source file is merged again when its size or mtime changed (a rerun with
    ``--no-skip``), so the newer payload lands in the current open part; the
    older version stays in the part it was merged into.
    """
    week = partition or week_partition()
    report = MergeReport(partition=week)
    source_dir = raw_dir(data_dir, dataset.task, week)
    if not source_dir.is_dir():
        return report

    manifest_path = merge_manifest_path(data_dir, week, task=dataset.task)
    manifest = _load_manifest(manifest_path, week)
    sources: dict[str, list[int]] = manifest["sources"]
    parts: list[dict[str, Any]] = manifest["parts"]
    pending = [
        path
        for path in sorted(source_dir.glob("*.json"))
        if sources.get(path.name) != _source_stat(path)
    ]
    if not pending:
        logger.debug(f"[merge] {week}: no new {dataset.task} file")
        return report

    open_part = _open_part(parts)
    records = (
        _read_part_records(data_dir, week, dataset.task, open_part)
        if open_part is not None
        else []
    )
    for raw_file in pending:
        record = _read_raw_record(raw_file)
        record_bytes = _record_size(record)
        if open_part is not None and _should_roll(
            open_part, record_bytes, max_size_bytes, max_files
        ):
            report.parts_written.append(
                _flush_part(
                    data_dir, week, dataset.task, open_part, records, closed=True
                )
            )
            open_part, records = None, []
        if open_part is None:
            open_part, records = _new_part(parts), []
        records.append(record)
        open_part["records"] += 1
        open_part["records_bytes"] += record_bytes
        open_part["sources"].append(raw_file.name)
        sources[raw_file.name] = _source_stat(raw_file)
        report.merged_files.append(raw_file.name)
        report.records_added += 1

    if open_part is not None:
        report.parts_written.append(
            _flush_part(data_dir, week, dataset.task, open_part, records, closed=False)
        )
    manifest["updated_at"] = _now()
    save_json_atomic(manifest_path, manifest, compact=True)
    logger.info(
        f"[merge] {dataset.task} {week}: {len(report.merged_files)} source file(s) -> "
        f"{len(report.parts_written)} part(s)"
    )
    return report


def upload_merged(
    data_dir: str,
    *,
    partition: str | None = None,
    client: Any,
    bucket: str = DEFAULT_BUCKET,
    dataset: MergeDataset = PRODUCT_DATASET,
) -> list[str]:
    """Upload every part whose bytes are not on R2 yet; return the keys sent."""
    week = partition or week_partition()
    manifest_path = merge_manifest_path(data_dir, week, task=dataset.task)
    manifest = _load_manifest(manifest_path, week)
    uploaded: list[str] = []
    for part in manifest["parts"]:
        size = int(part.get("size_bytes") or 0)
        if size > 0 and part.get("uploaded_at") and part.get("uploaded_size") == size:
            continue
        path = merge_part_path(data_dir, int(part["part"]), week, task=dataset.task)
        if not path.is_file():
            raise MergeError(f"merge part {path} is missing; cannot upload")
        key = r2_key(week, path.name, dataset.r2_prefix)
        uploaded_bytes = upload_object(bucket=bucket, key=key, path=path, client=client)
        remote = object_size(bucket=bucket, key=key, client=client)
        if uploaded_bytes != size or remote != size:
            raise R2Error(
                f"{key}: local {size} bytes, uploaded {uploaded_bytes}, remote {remote}"
            )
        part["uploaded_at"] = _now()
        part["uploaded_size"] = size
        uploaded.append(key)
        # Persist after each object so a later failure does not re-upload the
        # parts that already landed.
        save_json_atomic(manifest_path, manifest, compact=True)
    return uploaded


def merge_and_upload(
    data_dir: str,
    *,
    partition: str | None = None,
    max_size_bytes: int = DEFAULT_MAX_SIZE_BYTES,
    max_files: int = DEFAULT_MAX_FILES,
    client: Any | None = None,
    bucket: str = DEFAULT_BUCKET,
    dataset: MergeDataset = PRODUCT_DATASET,
) -> MergeReport:
    """Merge the week's source files and, when a client is given, publish them."""
    report = merge_raw_files(
        data_dir,
        partition=partition,
        max_size_bytes=max_size_bytes,
        max_files=max_files,
        dataset=dataset,
    )
    if client is not None:
        report.parts_uploaded = upload_merged(
            data_dir,
            partition=report.partition,
            client=client,
            bucket=bucket,
            dataset=dataset,
        )
    return report


# ---------------------------------------------------------------------------
# Manifest / part helpers
# ---------------------------------------------------------------------------


def _load_manifest(path: Path, week: str) -> dict[str, Any]:
    if not path.is_file():
        return {"week": week, "sources": {}, "parts": [], "updated_at": _now()}
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise MergeError(f"cannot read merge manifest {path}: {error}") from error
    if not isinstance(manifest, dict):
        raise MergeError(f"merge manifest {path} is not a JSON object")
    manifest.setdefault("week", week)
    manifest.setdefault("sources", {})
    manifest.setdefault("parts", [])
    return manifest


def _open_part(parts: list[dict[str, Any]]) -> dict[str, Any] | None:
    if parts and not parts[-1].get("closed"):
        return parts[-1]
    return None


def _new_part(parts: list[dict[str, Any]]) -> dict[str, Any]:
    number = int(parts[-1]["part"]) + 1 if parts else 1
    part: dict[str, Any] = {
        "part": number,
        "records": 0,
        "records_bytes": 0,
        "sources": [],
        "size_bytes": 0,
        "created_at": _now(),
        "updated_at": _now(),
        "closed": False,
        "uploaded_at": None,
        "uploaded_size": None,
    }
    parts.append(part)
    return part


def _should_roll(
    part: dict[str, Any],
    next_bytes: int,
    max_size_bytes: int,
    max_files: int,
) -> bool:
    """True when the next record must start a new part."""
    if int(part["records"]) >= max_files:
        return True
    return int(part["records"]) > 0 and (
        int(part["records_bytes"]) + next_bytes > max_size_bytes
    )


def _read_part_records(
    data_dir: str, week: str, task: str, part: dict[str, Any]
) -> list[Any]:
    path = merge_part_path(data_dir, int(part["part"]), week, task=task)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise MergeError(f"cannot read open merge part {path}: {error}") from error
    records = document.get("records") if isinstance(document, dict) else None
    if not isinstance(records, list):
        raise MergeError(f"open merge part {path} has no records list")
    return records


def _flush_part(
    data_dir: str,
    week: str,
    task: str,
    part: dict[str, Any],
    records: list[Any],
    *,
    closed: bool,
) -> Path:
    """Write the part file (compact JSON) and update its manifest entry."""
    updated_at = _now()
    document = {
        "metadata": {
            "week": week,
            "part": part["part"],
            "records": len(records),
            "source_files": part["sources"],
            "created_at": part["created_at"],
            "updated_at": updated_at,
        },
        "records": records,
    }
    text = json.dumps(document, ensure_ascii=False, separators=COMPACT_SEPARATORS)
    path = merge_part_path(data_dir, int(part["part"]), week, task=task)
    save_text_atomic(path, text)
    part["records"] = len(records)
    part["size_bytes"] = len(text.encode("utf-8"))
    part["updated_at"] = updated_at
    part["closed"] = closed
    return path


def _read_raw_record(path: Path) -> dict[str, Any]:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise MergeError(f"cannot read raw file {path}: {error}") from error
    if not isinstance(record, dict):
        raise MergeError(f"raw file {path} is not a JSON object")
    return record


def _record_size(record: dict[str, Any]) -> int:
    return len(
        json.dumps(record, ensure_ascii=False, separators=COMPACT_SEPARATORS).encode(
            "utf-8"
        )
    )


def _source_stat(path: Path) -> list[int]:
    stat = path.stat()
    return [stat.st_size, stat.st_mtime_ns]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
