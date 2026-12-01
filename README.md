# SDS extractor

A Python pipeline that extracts **trade name**, **revision date** and **hazard statements** from Safety Data Sheet PDFs. The output is JSON/CSV for import into a master data management system.

The pipeline has three components. Each one writes its own log file:

| Step | Script | Input → output |
|---|---|---|
| 1 | `src/pdf_preparation.py` | `data/*.pdf` → `prepared/*.json` + page previews (notebook steps 1–6: inventory, naive text, rendering, spans, overlays, clean text) |
| 2 | `src/extraction.py` | `prepared/*.json` → `output/extracted.json` / `.csv` (rule-based) |
| 3 | `src/llm_fallback.py` | `output/extracted.json` → `output/final.json` / `.csv` (LLM only for ambiguous trade names) |

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
cp /path/to/*.pdf data/
./run_pipeline.sh          # steps 1 → 2 → 3, logs in logs/<step>_<run_id>.log
pytest
```

The LLM step needs [Ollama](https://ollama.com) running and the model pulled (`ollama pull qwen2.5:7b-instruct`). Options:
- `--force` runs the LLM on every record, for evaluation;
- `--dry-run` only logs the prompts.

## Results

| File | Trade name | Revision date | Hazard statements | Status |
|---|---|---|---|---|
| 120636860 | Super Silicone Kitchen | 15/07/2026 | EUH208, EUH210 | needs_review |
| 123006278 | Kroon-Oil Fuel Optimix 2T | 21/07/2026 | H224, H304, H315, H336, H411 | ok |
| 128374293 | BISON KIT TRANSPARANT | 20/04/2026 | H225, H319, H336, EUH066 | needs_review |

**Key finding:** in the two Bolton sheets a distributor overlay (e.g. `BIS CONTACT KIT TR BD 100ML*6 NLFR`) is printed over the manufacturer's trade name on every page. The pipeline detects it from the PDF drawing order, returns the manufacturer name and flags the record for review.

## Documentation

- [`docs/DOCUMENTATION.md`](docs/DOCUMENTATION.md): methodology, decisions and assumptions, implementation, limitations, run details and prompt design.
- [`notebooks/01_explore_sds.ipynb`](notebooks/01_explore_sds.ipynb): step-by-step exploration of the PDFs that led to the design.

## Use of AI assistants

An AI assistant (Claude) was used to inspect the PDFs, scaffold the code and draft the documentation. Verification:
- the expected values were checked by hand against the rendered pages;
- the overlay finding was confirmed by rendering the pages and inspecting the drawing order;
- golden and unit tests pin the behaviour.
