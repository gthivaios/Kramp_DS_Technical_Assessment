# SDS extractor

A Python pipeline that extracts **trade name**, **revision date** and **hazard statements** from Safety Data Sheet PDFs. The output is JSON/CSV for import into a master data management system.

One command runs the whole pipeline. The three components pass data in memory. All scripts write to one log file, `logs/pipeline.log`, which follows the exploration notebook step by step (`## 1. Inventory` … `## 12.`), with the same tables and printouts as the notebook cells:

| Component | Script | Does |
|---|---|---|
| 1 | `src/pdf_preparation.py` | PDF → clean text; detects distributor overlays and invisible text (notebook steps 1–6) |
| 2 | `src/extraction.py` | Rule-based extraction of the three fields from sections 1.1 and 2.2 |
| 3 | `src/llm_fallback.py` | Local LLM (Ollama), only when the trade name is missing or ambiguous |

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
cp /path/to/*.pdf data/

python src/main.py               # everything → output/results.json/.csv + logs/pipeline.log
python src/pdf_preparation.py    # only component 1 (steps 1–6), log only
python src/extraction.py         # only component 2 (steps 7–11), log only
python src/llm_fallback.py       # only component 3 (step 12), log only
pytest
```

The LLM step needs [Ollama](https://ollama.com) running and the model pulled (`ollama pull qwen2.5:7b-instruct`). It is only contacted when a record needs it. Model, options and `FORCE` (run the LLM on every record, for evaluation) are constants at the top of `src/llm_fallback.py`.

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
