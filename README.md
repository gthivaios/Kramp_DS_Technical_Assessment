# Kramp DS Technical Assessment: SDS product information extraction

A Python pipeline that extracts the **trade name**, **revision date** and **hazard statements** from Safety Data Sheet (SDS) PDFs, ready for import into a master data management system.

One command runs three components. The data passes between them in memory:

| # | Component | What it does |
|---|---|---|
| 1 | `src/pdf_preparation.py` | PDF → clean text. Detects distributor overlays printed over the trade name, and invisible text |
| 2 | `src/extraction.py` | Rule-based extraction of the three fields from SDS sections 1.1 and 2.2 |
| 3 | `src/llm_validation.py` | A local LLM (Ollama) extracts the same fields with Pydantic structured output; its answer is compared with the rules field by field |

All scripts write to one log file, `logs/pipeline.log`. It follows the exploration notebook step by step (`## 1. Inventory` … `## 12. LLM validation`), with the same tables and printouts.

---

## 1. Requirements

- **Python 3.10 or newer** (developed with 3.13)
- **Git**
- **Optional, for component 3:** [Ollama](https://ollama.com/download) with the model `qwen2.5:7b-instruct` (about 4.7 GB). Without Ollama the pipeline still runs; the LLM validation is then logged as `not run`.

## 2. Get the code

```bash
git clone https://github.com/<your-username>/Kramp_DS_Technical_Assessment.git
cd Kramp_DS_Technical_Assessment
```

## 3. Create a virtual environment and install the dependencies

**macOS / Linux**

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
```

**Windows (PowerShell)**

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt -r requirements-dev.txt
```

`requirements.txt` is what the pipeline needs (PyMuPDF, pandas, Pydantic, the Ollama client). `requirements-dev.txt` adds pytest and JupyterLab, for the tests and the notebook.

## 4. Add the SDS PDFs

The PDFs are **not included** in the repository. Copy the three SDS files into the `data/` folder:

```
data/
├── assSDS-120636860.pdf
├── assSDS-123006278.pdf
└── assSDS-128374293.pdf
```

Any SDS PDF placed in `data/` is processed. If the folder has no PDFs, the run stops with a clear message.

## 5. (Optional) Set up the LLM for component 3

1. Install Ollama from <https://ollama.com/download> and start it. The desktop app starts it automatically; otherwise run `ollama serve`.
2. Download the model:

   ```bash
   ollama pull qwen2.5:7b-instruct
   ```

The model name and its settings (temperature 0, seed 42, context 4096) are constants at the top of `src/llm_validation.py`.

## 6. Run the pipeline

From the repository folder, with the virtual environment active:

```bash
python src/main.py
```

This produces:

| File | Contents |
|---|---|
| `output/results.json` | One record per PDF: `trade_name`, `trade_name_visible_overlay`, `revision_date`, `hazard_statements`, `status`, `warnings`, `llm_validation` |
| `output/results.csv` | The same records as a flat table |
| `logs/pipeline.log` | The full log of the run: steps 1–12, with the tables and texts of each step. New runs are added at the end under a `RUN <time> - <script>` header |

`status` is `ok`, `needs_review` (a warning was raised, e.g. an overlay or a rule/LLM disagreement) or `failed` (trade name or revision date missing).

### Run a single component

Each component can also run on its own. It writes only its own steps to `logs/pipeline.log`, and writes no data files:

```bash
python src/pdf_preparation.py    # component 1: steps 1–6
python src/extraction.py         # component 2: steps 7–11
python src/llm_validation.py     # component 3: step 12
```

No command-line arguments are needed; paths are relative to the repository.

## 7. Run the tests

```bash
pytest
```

This runs 18 tests:
- golden tests for the three PDFs (skipped if the PDFs are not in `data/`);
- unit tests for the extraction rules;
- tests for the LLM validation with a fake client, so no Ollama is needed.

## 8. Open the exploration notebook (optional)

```bash
jupyter lab notebooks/01_explore_sds.ipynb
```

The notebook walks through the PDFs step by step, including rendered page images, and shows the findings behind the design. It already contains the outputs of a run.

---

## Results on the three sample SDSs

| File | Trade name | Revision date | Hazard statements | Status |
|---|---|---|---|---|
| assSDS-120636860.pdf | Super Silicone Kitchen | 15/07/2026 | EUH208, EUH210 | needs_review |
| assSDS-123006278.pdf | Kroon-Oil Fuel Optimix 2T | 21/07/2026 | H224, H304, H315, H336, H411 | ok |
| assSDS-128374293.pdf | BISON KIT TRANSPARANT | 20/04/2026 | H225, H319, H336, EUH066 | needs_review |

**Key finding:** in the two Bolton sheets a distributor overlay (e.g. `BIS CONTACT KIT TR BD 100ML*6 NLFR`) is printed over the manufacturer's trade name on every page. The pipeline detects it from the PDF drawing order, returns the manufacturer's name and flags the record for review. Both `needs_review` flags point to decisions that need stakeholder input; see the documentation.

## Repository structure

```
Kramp_DS_Technical_Assessment/
├── src/
│   ├── main.py                 # one command: components 1 → 2 → 3, writes the results
│   ├── pdf_preparation.py      # component 1
│   ├── extraction.py           # component 2 (labels and patterns at the top)
│   └── llm_validation.py       # component 3 (model, options, prompt and Pydantic model at the top)
├── notebooks/01_explore_sds.ipynb
├── docs/DOCUMENTATION.md       # methodology, decisions and assumptions, implementation, limitations
├── tests/                      # pytest
├── data/                       # put the SDS PDFs here (not in the repository)
├── output/                     # results.json, results.csv (sample run included)
├── logs/                       # pipeline.log (sample run included)
├── requirements.txt
└── requirements-dev.txt
```

## Documentation

[`docs/DOCUMENTATION.md`](docs/DOCUMENTATION.md) covers:
- the task;
- the methodology (PDF preparation, section segmentation, revision date, hazard statements, LLM validation);
- decisions, assumptions and the questions for stakeholders;
- the implementation, known limitations and next steps;
- run details: model, settings and prompt design.

## Use of AI assistants

An AI assistant (Claude) was used to inspect the PDFs, scaffold the code and draft the documentation. To verify its output:
- the expected values were checked by hand against the rendered pages;
- the overlay finding was confirmed by rendering the pages and inspecting the drawing order;
- golden and unit tests pin the behaviour.
