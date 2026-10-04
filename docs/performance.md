# File I/O performance: async vs sync

Benchmarks of `src/utils/file_util.py` on local storage. The numbers below were
produced with `uv run pytest tests/test_file_util.py -v -s` (the benchmark
classes write `NUM_FILES = 500` small files per case).

| Operation | Async (files/sec) | Sync (files/sec) | Winner |
|-----------|-------------------|-----------------|--------|
| Read JSON | ~7,100 | ~44,700 | Sync (6x faster) |
| Read HTML | ~4,600 | ~16,500 | Sync (3.5x faster) |
| Read CSV | ~5,500 | ~34,000 | Sync (6x faster) |
| Read YAML | ~4,200 | ~9,100 | Sync (2x faster) |
| Save JSON | ~6,000 | ~9,000 | Sync (1.5x faster) |
| Save HTML | ~6,300 | ~11,100 | Sync (1.8x faster) |

## Why sync is faster for local files

1. **Async overhead**: `asyncio.gather()` plus `aiofiles` adds task scheduling
   and context switching. `aiofiles` uses threads internally because the OS has
   no true async file API.
2. **No real I/O wait**: on SSDs local reads and writes are fast enough that
   there is no waiting time to overlap.
3. **When async helps**: network I/O (HTTP, databases) has real latency to
   overlap with other work.

## Recommendation

Use the sync helpers (`read_file`, `save_file`) for local files, and the async
helpers (`aread_file`, `asave_file`) when the call is part of a larger async
pipeline (for example alongside `adownload_image`) or when the storage is
remote.
