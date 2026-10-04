import re

from pathlib import Path

from src.scraper.common.storage import (
    html_path,
    merge_dir,
    merge_manifest_path,
    merge_part_path,
    raw_path,
    reviews_path,
    save_json_atomic,
    save_text_atomic,
    week_partition,
)


def test_week_partition_is_a_date() -> None:
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", week_partition())


def test_paths_use_the_partition() -> None:
    assert raw_path("data", "111", "2026-01-05") == Path(
        "data/raw/product/2026-01-05/111.json"
    )
    assert reviews_path("data", "111", "2026-01-05") == Path(
        "data/raw/review/2026-01-05/111.json"
    )
    assert html_path("data", "111", "2026-01-05") == Path(
        "data/html/product/2026-01-05/111.html"
    )
    assert merge_dir("data", "2026-01-05") == Path("data/merge/product/2026-01-05")
    assert merge_dir("data", "2026-01-05", task="review") == Path(
        "data/merge/review/2026-01-05"
    )
    assert merge_part_path("data", 7, "2026-01-05") == Path(
        "data/merge/product/2026-01-05/part-00007.json"
    )
    assert merge_manifest_path("data", "2026-01-05") == Path(
        "data/merge/product/2026-01-05/manifest.json"
    )


def test_save_json_atomic_creates_parents_and_roundtrips(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "data.json"
    save_json_atomic(target, {"a": 1, "unicode": "xin chào"})
    assert target.read_text(encoding="utf-8") == '{"a": 1, "unicode": "xin chào"}'
    assert list(target.parent.glob("*.tmp")) == []


def test_save_json_atomic_compact_drops_separator_whitespace(tmp_path: Path) -> None:
    target = tmp_path / "data.json"
    save_json_atomic(target, {"a": 1, "b": [1, 2]}, compact=True)
    assert target.read_text(encoding="utf-8") == '{"a":1,"b":[1,2]}'


def test_save_text_atomic_roundtrips(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "page.html"
    save_text_atomic(target, "<html></html>")
    assert target.read_text(encoding="utf-8") == "<html></html>"
