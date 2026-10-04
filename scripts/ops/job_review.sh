#!/usr/bin/env bash
# Job review: collect the comments of the shared source, chunked so a throttle
# only costs one chunk. A chunk whose bundles are all complete is skipped
# (a partial bundle with complete=false counts as missing).
#
#   SRC=configs/product/ids_500.yaml bash scripts/ops/job_review.sh
#
# Run it after the product job. The review job owns a dedicated Chrome profile
# (REVIEW_BROWSER_ID, default 8) behind PROXY_URL and never attaches to the
# login browser; the scraper renews the verification gate itself (ADR-018:
# captcha -> clear storage -> browser restart -> IP rotation). A chunk that
# still blocks is retried after the cooldown.
set -uo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_DIR"

SRC="${SRC:-configs/product/ids_500.yaml}"
LOG="${LOG:-logs/job_review}"
CHUNK_DIR="${CHUNK_DIR:-configs/product/chunks_review}"
CHUNK="${CHUNK:-25}"
SLEEP_BLOCK="${SLEEP_BLOCK:-900}"
MAX_ROUNDS="${MAX_ROUNDS:-96}"

mkdir -p "$LOG" "$CHUNK_DIR"

uv run python - "$SRC" "$CHUNK_DIR" "$CHUNK" <<'PY'
"""Split the shared source into chunk YAML files."""
import pathlib
import sys

import yaml

src, dest, size = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), int(sys.argv[3])
ids = yaml.safe_load(src.read_text(encoding="utf-8"))["product_ids"]
for old in dest.glob("chunk_*.yaml"):
    old.unlink()
for index in range(0, len(ids), size):
    (dest / f"chunk_{index // size:03d}.yaml").write_text(
        yaml.safe_dump({"product_ids": ids[index:index + size]}, allow_unicode=True),
        encoding="utf-8",
    )
print(f"[chunks] {len(ids)} ids -> {len(list(dest.glob('chunk_*.yaml')))} chunk(s)")
PY

WEEK="$(uv run python -c 'from src.utils.file_util import get_past_weekday_date; print(get_past_weekday_date(0))')"
echo "== week partition: $WEEK"

for round in $(seq 1 "$MAX_ROUNDS"); do
  left=0
  for chunk_file in "$CHUNK_DIR"/chunk_*.yaml; do
    missing="$(uv run python - "$chunk_file" "$WEEK" <<'PY'
"""Count the ids of one chunk whose review bundle is missing or incomplete."""
import json
import pathlib
import sys

import yaml

ids = yaml.safe_load(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))["product_ids"]
week = sys.argv[2]
missing = 0
for pid in ids:
    path = pathlib.Path(f"data/raw/review/{week}/{pid}.json")
    if not path.exists():
        missing += 1
        continue
    try:
        bundle = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        missing += 1
        continue
    if bundle.get("complete", True) is False:
        missing += 1
print(missing)
PY
)"
    if [ "${missing:-0}" -eq 0 ]; then
      continue
    fi
    left=$((left + missing))
    name="$(basename "$chunk_file" .yaml)"
    echo "== reviews $name missing=$missing $(date -Is)"
    uv run python main.py scrape --ids-file "$chunk_file" --reviews-only \
      2>&1 | tee -a "$LOG/$name.log"
    rc=${PIPESTATUS[0]}
    if [ "$rc" -ne 0 ]; then
      echo "== review block (rc=$rc); sleep ${SLEEP_BLOCK}s"
      sleep "$SLEEP_BLOCK"
      continue 2
    fi
  done
  if [ "$left" -eq 0 ]; then
    echo "== review job done after $round round(s)"
    exit 0
  fi
done

echo "== review job gave up after $MAX_ROUNDS rounds"
exit 1
