#!/usr/bin/env bash
# Runs the three components in order with one shared run id.
# Extra arguments go to the LLM step, e.g.:  ./run_pipeline.sh --model llama3.1:8b --force
set -euo pipefail
RUN_ID="$(date +%Y%m%dT%H%M%S)"
python src/pdf_preparation.py --input data --output prepared --logs logs --run-id "$RUN_ID"
python src/extraction.py      --input prepared --output output --logs logs --run-id "$RUN_ID" || true   # exit 1 = some records failed; continue
python src/llm_fallback.py    --input output/extracted.json --prepared prepared --output output --logs logs --run-id "$RUN_ID" "$@"
