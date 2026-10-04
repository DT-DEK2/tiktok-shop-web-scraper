#!/usr/bin/env bash
# Job product: fetch the product payloads of the shared source, resumable.
#
#   SRC=configs/product/ids_500.yaml bash scripts/ops/job_product.sh
#
# The product scan never calls the review API. A risk-control block stops one
# pass; the next pass skips the products that already have a raw record, so the
# job always makes forward progress.
set -uo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_DIR"

SRC="${SRC:-configs/product/ids_500.yaml}"
LOG="${LOG:-logs/job_product}"
SLEEP_BLOCK="${SLEEP_BLOCK:-900}"
MAX_PASSES="${MAX_PASSES:-24}"

mkdir -p "$LOG"

for pass in $(seq 1 "$MAX_PASSES"); do
  echo "== product pass $pass $(date -Is)"
  uv run python main.py scrape --ids-file "$SRC" 2>&1 | tee -a "$LOG/run.log"
  rc=${PIPESTATUS[0]}
  if [ "$rc" -eq 0 ]; then
    echo "== product job done after $pass pass(es)"
    exit 0
  fi
  echo "== blocked (rc=$rc); sleep ${SLEEP_BLOCK}s"
  sleep "$SLEEP_BLOCK"
done

echo "== product job gave up after $MAX_PASSES passes"
exit 1
