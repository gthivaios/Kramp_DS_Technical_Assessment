# SDS Product Information Extraction

## 1. Task Title

**Extracting product information from Safety Data Sheets (SDS) for master data import**

## 2. Task Description

The company stocks technical products, including chemicals that may be classified as dangerous goods. If a warehouse incident happens, the fire department needs to know which products are present, in what quantities and where. To support this, product master data is combined with live inventory data.

This task covers a small part of that: building a reusable Python pipeline that extracts three attributes from SDS PDFs, ready for import into a master data management (MDM) system.

| Field | Definition | Source in SDS | Output format |
|---|---|---|---|
| **Trade name** | The commercial product name, exactly as written, in the original language. UFI and other product identifiers are excluded. | Section 1.1, *Product identifier* (`Handelsnaam`, `Trade name`, `Product name`) | String, unchanged |
| **Revision date** | Date of the latest SDS revision | Document header (`herzien op`, `Datum herziening`, `Revision date`) | `dd/mm/yyyy` |
| **Hazard statements** | H-codes (`H\d{3}`) and EUH-codes (`EUH\d{3}`) of the mixture | Section 2.2, *Label elements* (`Gevarenaanduidingen`, `Hazard statements`) | Comma-separated list |

**Input:** three real SDSs in Dutch, from two templates. Two were produced by Bolton (Bison/Griffon) with iText, and one by Kroon-Oil with Microsoft Word.

**Out of scope:** linking inventory, MDM integration, reporting and a user interface.

## 3. Methodology

The approach is **deterministic first, LLM as fallback**. All three fields follow the structure the regulation prescribes (REACH Annex II, CLP), so rules are accurate, fast, reproducible and auditable. That matters for data used in emergency response. An LLM is kept only for the one field that may need judgement, and it runs behind validation and grounding checks.

```
 data/*.pdf
     │  1. pdf_preparation.py   PyMuPDF: clean text, remove overlays & invisible text
     ▼
 prepared/*.json
     │  2. extraction.py        sections 1.1 / 2.2 → trade name, revision date, hazard codes
     ▼                          status ok / needs_review / failed
 output/extracted.json
     │  3. llm_fallback.py      only if trade name missing or ambiguous (Ollama, guarded)
     ▼
 output/final.json + final.csv          each step → logs/<step>_<run_id>.log
```

The design decisions came from exploring the files step by step first, in `notebooks/01_explore_sds.ipynb`.

### 3.1 PDF preparation with PyMuPDF

**Text layer check.** All three PDFs have a real text layer, about 2,000+ characters per page, so OCR is not needed. Very short extractions are logged as possibly scanned.

**Reading order.** Text is read in content-stream order (`get_text("dict", sort=False)`). This keeps label/value pairs together. Geometric sorting (`sort=True`) interleaves text that shares a line.

**Main finding: distributor overlays.** The rendered pages show that in both Bolton sheets the visible trade name is a distributor article description, not the manufacturer's name:

| | Text layer (original) | Visible on the page |
|---|---|---|
| 128374293 | `BISON KIT TRANSPARANT` | `BIS CONTACT KIT TR BD 100ML*6 NLFR` |
| 120636860 | `Super Silicone Kitchen` | `GRF SILICONE S-200 TR CQ 300ML*12 L001` |

The PDF drawing order (`seqno`) explains how this happens:

```
seqno 11   text      "Handelsnaam: BISON KIT TRANSPARANT"   (Arial)
seqno 385  rectangle white fill over the value
seqno 386  text      "BIS CONTACT KIT TR BD 100ML*6 NLFR"   (Helvetica)
```

The overlay appears on **every page**: on the trade name in the page header, and on the footer as well. A naive extractor returns a mix of both names, e.g. `GRFSuperSILICONESilicone S-200KitchenTR CQ 300ML*12 L001`.

**Rules derived from this:**

| Text type | Detection | Handling |
|---|---|---|
| Overlay | Text drawn *after* a small white rectangle that hides *earlier* text | Removed from the main text and reported separately |
| Masked original | Text drawn *before* such a rectangle | Kept: it is the source document's content |
| Invisible | White text with no coloured fill behind it | Dropped |
| White on a coloured bar | White text over a non-white fill (e.g. Kroon's `RUBRIEK n` headings) | Kept: it is visible |

A white rectangle with text on top but **nothing underneath** is a normal table-cell background, not an overlay. Requiring hidden text underneath avoids those false positives.

### 3.2 Section segmentation

The cleaned text of all pages is concatenated, and sections are cut using heading patterns:

| Section | Start | End |
|---|---|---|
| 1.1 | `^[\W\s]*1\.1\.?\s` | `^[\W\s]*1\.2\.?\s` |
| 2.2 | `^[\W\s]*2\.2\.?\s` | `^[\W\s]*2\.3\.?\s` or `RUBRIEK/SECTION/ABSCHNITT 3` |

- Segmenting the **concatenated** text matters because section 2.2 can cross a page break. In the BISON sheet, `EUH066` is on page 2.
- The patterns accept the leading bullets (`·`) and optional trailing dots (`2.2.`) used by both templates.
- Patterns and labels (NL/EN/DE) are kept in one clearly marked configuration block at the top of `src/extraction.py`, so adding a language or supplier means editing lists, not logic.

**Trade name inside 1.1.** The value after a trade-name label is extracted. Two layouts are supported: inline `Handelsnaam: value`, and two-column `Handelsnaam` followed by `: value` on the next line (Kroon). A trailing `UFI:` is stripped. The name repeated in page headers is used as a cross-check: if the candidates disagree, a warning is raised.

### 3.3 Revision date

The sheets contain several dates that are easy to confuse:

| File | Dates present | Revision date |
|---|---|---|
| 120636860 | Afdrukdatum 15.07.2026, herzien op 15.07.2026, vorige versie 16.05.2023 | 15/07/2026 |
| 123006278 | Datum van uitgave 22-11-2018, Datum herziening 21-7-2026, Vervangt versie van 7-12-2023 | 21/07/2026 |
| 128374293 | **Afdrukdatum 08.07.2026**, herzien op 20.04.2026 | 20/04/2026 |

**Rules:**
1. Only **revision labels** are used. Print, issue and "supersedes" dates are never used, not even as a fallback.
2. Both label orders are matched: `Label: date` and `date (Label)`, as in the Kroon footer `21-7-2026 (Datum herziening)`.
3. Accepted formats are `dd.mm.yyyy`, `d-m-yyyy`, `dd/mm/yyyy` and ISO `yyyy-mm-dd`. Dates are parsed **day-first** (EU documents) and rejected if invalid, e.g. 31.02.
4. The revision date repeats in every page header, so the **most frequent** value is chosen. If values conflict, a warning is raised.
5. Output is normalised to `dd/mm/yyyy`.

### 3.4 Hazard statements

**Pattern:** `\b(EUH\d{3}|H\d{3}[A-Za-z]{0,2})\b`. This matches H- and EUH-codes, including suffixed codes such as `H361f` and `H360Fd`. P-codes are excluded by the pattern itself.

**Scope is restricted to section 2.2.** The other sections list the hazards of the *components* (2.1, section 3, section 16), not of the mixture:

| File | Codes anywhere in the document | Codes in 2.2 (returned) |
|---|---|---|
| 120636860 | 12 codes, incl. H314, H351, H318 | EUH208, EUH210 |
| 123006278 | H224, H315, H336, H304, H411, EUH066 | H224, H304, H315, H336, H411 |
| 128374293 | H225, H319, H336, EUH066, H361f, H400, H410, H317 | H225, H319, H336, EUH066 |

Codes are de-duplicated and keep the order they appear in the document.

**Edge case:** in Super Silicone, `Gevarenaanduidingen` reads *Niet van toepassing*, but `EUH208`/`EUH210` appear under *Aanvullende gegevens*. They are **included**, because the field definition explicitly covers `EUH\d{3}`, and a warning is raised.

### 3.5 LLM as fallback mechanism

**When it runs.** Only for the trade name, and only when the rules find no value or find disagreeing candidates. `--force` runs it on every record for evaluation. On the three sample files the rules resolve every field, so in a normal run the LLM is not triggered, and Ollama is not even contacted.

**Why not use an LLM for everything:**
- The fields follow a prescribed structure, so rules are accurate here.
- The data is safety-critical, so the output must be reproducible and explainable.
- Rules have no cost and need no GPU, and they take about 1 s for 3 files.

**Configuration:**

| Setting | Value |
|---|---|
| Runtime | Ollama (local) |
| Model | `qwen2.5:7b-instruct` (configurable via `--model`) |
| Temperature | 0 |
| Seed | 42 |
| Context window | 4096 tokens (input capped to section 1.1, max 3,000 chars) |
| Output | Constrained by a JSON schema (see the two modes below) |

**Lesson from testing: grounding is necessary but not sufficient.** In an early experiment the model was given the *naive* text (`sort=True`, overlay not removed). It returned `BISBISONCONTACTKIT TRANSPARANTKIT TR BD 100ML*6 NLFR`, the interleaved line copied as-is. In that input the instructions "copy exactly" and "exclude identifiers" contradict each other, and a plain grounding check passes because the garbled string really is in the input. The design below came out of that experiment.

**Design: five safeguards.**

1. **Clean input only.** The model receives section 1.1 from the text produced by `pdf_preparation.py`, with overlays already removed.
2. **Choose, don't generate.** When there are two or more candidates (the rule-based names plus the visible overlay), the model works in **choose mode**. The JSON schema restricts `trade_name` to an `enum` of exactly those candidates plus `null`, so it cannot return a merged or invented string. With fewer candidates it works in **extract mode**, where it returns `{trade_name, evidence}`.
3. **Grounding.** In choose mode the answer must be one of the candidates. In extract mode it must appear within **one line** of the section text, so names stitched together across lines are rejected.
4. **Post-validation.** An answer that looks like an article description is rejected, whatever mode it came from. The checks are: pack size (`\d+ML`, `5L`, `KG`), multiplier (`*6`, `x12`), concatenated language codes (`NLFR`), digit runs of 6 or more, and `UFI`.
5. **Rules win.** The rule value is never overwritten.
   - An accepted LLM value only fills a *missing* name, with `provenance.method = "llm"` and status `needs_review`.
   - If the LLM disagrees with the rule value, the disagreement is logged and flagged `needs_review`.

**Prompt design.** Each prompt is a short task statement plus explicit rules:
- the trade name is the manufacturer's commercial name, verbatim, in the original language;
- it is *not* a UFI, an article number, or a description with pack size, case quantity or language codes.

The choose prompt lists the candidates and includes section 1.1 for context, and asks for a one-sentence reason. The extract prompt asks for an `evidence` line. The full prompts are in `src/llm_fallback.py`, and every prompt that is sent is written to the log.

### 3.6 Decisions, assumptions and rationale

**Design decisions**

| # | Decision | Reason | Alternative considered |
|---|---|---|---|
| D1 | Rule-based extraction as the primary method | The fields follow a structure set by regulation (REACH Annex II, CLP). Rules are exact, reproducible, auditable and free, which matters for safety-critical data used in emergency response. | An LLM for every field: more flexible, but non-deterministic, harder to audit, and adds cost and latency. |
| D2 | LLM only as a fallback, and only for the trade name | The trade name is the only field that may need judgement, e.g. picking the commercial name among several candidates. | No LLM at all: simpler, but fails on non-standard layouts at scale. |
| D3 | No LLM for hazard statements | Codes have a fixed format and a regex finds them exactly. An LLM risks adding codes from its own knowledge or from component sections, dropping codes, or "correcting" suffixes. Checking its output would need the regex anyway. | An LLM to *locate* the section in unnumbered layouts. This is a future option; the codes would still come from the regex. |
| D4 | Detect overlays from the PDF drawing order (`seqno`) | The overlay is a structural PDF problem, not a language problem. Drawing order is objective, while text-only extraction mixes the two names. | Taking the name from page 2+ headers: that fails here, because the headers are covered too. An LLM on the raw text: it returned the interleaved string (§3.5). |
| D5 | Segment sections on the text of all pages concatenated | Sections cross page breaks (EUH066 in the BISON sheet is on page 2). | Per-page processing: misses continued sections. |
| D6 | Labels and section patterns in one configuration block at the top of `extraction.py` | Keeps all rules in one file that can be read and explained; no extra dependency. | A separate YAML config: worth it once non-developers maintain labels or many suppliers are added. |
| D7 | Status `ok` / `needs_review` / `failed`, plus a per-field `provenance` | For master data, a flagged value is better than a silently wrong one. Provenance makes every value traceable to the source. | Output values only: smaller, but impossible to audit. |
| D8 | JSON as the primary output, CSV as a convenience | JSON keeps lists, warnings and provenance. CSV is easy to inspect or import. | A database: unnecessary for a prototype. |
| D9 | Three independent scripts that hand off through files (`prepared/` → `output/extracted.json` → `output/final.json`) | Each step can be run, inspected and re-run on its own, e.g. the LLM step with another model, without re-parsing PDFs. Each step has its own log. | One monolithic script: simpler to call, harder to debug. |
| D10 | The LLM chooses among candidates through a schema `enum` | Makes merged or invented names impossible in the common ambiguous case (§3.5). | Free generation with grounding only: this let the garbled string through. |

**Assumptions about the data and requirements**

| # | Assumption | Reason | To confirm with stakeholders |
|---|---|---|---|
| A1 | `trade_name` is the **manufacturer's name** from the text layer. The visible distributor overlay is stored separately in `trade_name_visible_overlay`. | The overlay contains pack size, case quantity and language variant, i.e. "other product identifiers" that the spec says to exclude. The distributor's description already exists in its own item master. | Which name should go to the MDM? Should the overlay go to a separate field? |
| A2 | Supplementary **EUH codes** are included, even when 2.2 says *Niet van toepassing* | The field definition explicitly covers `EUH\d{3}`. | Should EUH codes share a field with H-codes, or have their own? |
| A3 | Suffixed codes (`H361f`, `H360Fd`) are kept **as written** | "Extract the list" means without changing it; the suffix carries meaning (fertility vs development). | Keep the suffix, or normalise to three digits? |
| A4 | Only codes in **section 2.2** count as hazard statements of the mixture | Codes in 2.1, section 3 and section 16 belong to the components. | — |
| A5 | The revision date comes **only** from revision labels. Print, issue and "supersedes" dates are never used, not even as a fallback. | A wrong date is worse than a missing one; a missing date is flagged `failed`. | — |
| A6 | Dates are parsed **day-first** | The documents are EU SDSs, where `dd.mm.yyyy` / `d-m-yyyy` is standard. | — |
| A7 | One SDS = one product, and the filename identifies it | The task supplies one SDS per product. | How is the SDS-to-article link made in production? Which version or language wins when there are several? |
| A8 | PDFs have a text layer; OCR is out of scope | All three samples are digital. | Share of scanned SDSs in the real catalogue? |
| A9 | `needs_review` records still go to the output, with a flag | The prototype has no review workflow. | A review queue, or import with a flag? |

## 4. Implementation

### 4.1 Repository structure

```
sds-extractor/
├── src/
│   ├── pdf_preparation.py      # component 1: PDF → clean text per page (+ overlays, invisible text)
│   ├── extraction.py           # component 2: sections + rule-based fields; config block at the top
│   └── llm_fallback.py         # component 3: Ollama fallback for the trade name (choose/extract, guarded)
├── run_pipeline.sh             # runs 1 → 2 → 3 with one shared run id
├── notebooks/01_explore_sds.ipynb   # step-by-step exploration behind the design
├── tests/                      # golden tests + unit tests per component (LLM mocked)
├── data/                       # input PDFs (not committed)
├── prepared/                   # output of step 1: one JSON per PDF + previews/*.png (re-created each run)
├── output/                     # extracted.json/.csv (step 2), final.json/.csv (step 3)
├── logs/                       # <step>_<run_id>.log for each component
├── requirements.txt            # pymupdf, ollama
└── requirements-dev.txt        # pytest, jupyterlab, pandas
```

### 4.2 How to run

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
cp /path/to/*.pdf data/

./run_pipeline.sh                     # all three steps
pytest                                # 15 tests
```

Or step by step:

```bash
python src/pdf_preparation.py --input data --output prepared --logs logs
python src/extraction.py      --input prepared --output output --logs logs
python src/llm_fallback.py    --input output/extracted.json --prepared prepared --output output --logs logs \
                              --model qwen2.5:7b-instruct   # add --force to evaluate on every record,
                                                            #     --dry-run to log prompts without calling the model
```

The LLM step needs Ollama running and the model pulled (`ollama pull qwen2.5:7b-instruct`). If it can't be reached, the step logs an error and continues as a dry run. Every script returns exit code `1` if any record ends as `failed`.

### 4.3 The three components

**1. `pdf_preparation.py`** — PDF → `prepared/<name>.json`

This is the script version of notebook sections 1–6. It runs the same six steps on every PDF and logs what each notebook cell showed:

| Step | What it does | Logged |
|---|---|---|
| 1 Inventory | Page count, text layer, producer/creator, SHA-256 | Counts and metadata; a warning if the PDF is probably scanned |
| 2 Naive extraction | Section 1.1 in content-stream order vs `sort=True` | Both snippets, and whether they differ (interleaving) |
| 3 Rendering | PNG of the top of page 1, in `prepared/previews/` | The file path (`--no-previews` skips this step) |
| 4 Text spans | Font, size, colour and position of the page-1 header spans | The spans table, the fonts used and the white spans |
| 5 Drawing order | White masks that hide earlier text and have new text on top | Page-1 evidence (seqno under/over) and a summary per distinct overlay |
| 6 Clean text | Overlay and invisible text removed; white headings on coloured bars kept | Characters per page, every dropped span, section 1.1 after cleaning |

The JSON holds the page texts, the overlays (with the text they cover and the drawing-order trace), the dropped spans, the SHA-256 and the metadata. Summaries go to the log at INFO level and detailed blocks at DEBUG; the log file always gets both.

**2. `extraction.py`** — `prepared/*.json` → `output/extracted.json` + `.csv`

It concatenates the pages, cuts sections 1.1 and 2.2, and extracts the three fields. It records the trade-name candidates and the visible overlay for step 3, and sets the status:
- `failed`: trade name or revision date missing;
- `needs_review`: any warning raised;
- `ok`: neither of the above.

*Logged:* each field's value **with its evidence snippet**, the trade-name candidates, the overlay, how often the revision date was seen, the other dates that were ignored, the codes outside 2.2 that were ignored, every warning and the status.

**3. `llm_fallback.py`** — `output/extracted.json` → `output/final.json` + `.csv`

It decides per record whether the LLM is needed, builds a choose or extract request, calls Ollama, then validates and merges the answer by the rules in §3.5.

*Logged:* the run settings (model, temperature, seed, context), the model digest, which records need the LLM and why, the mode, **the full prompt and schema**, the raw answer with its latency, acceptance or the reason for rejection, the final value and the status.

A failure in one file is logged with its traceback, and that file is marked `failed`. The batch continues.

### 4.4 Output schema

One record per SDS, in `output/final.json` (`extracted.json` has the same records without the `llm` block). A flat CSV is also written for convenience.

```json
{
  "source_file": "assSDS-128374293.pdf",
  "sha256": "ece185b5a2e6...",
  "trade_name": "BISON KIT TRANSPARANT",
  "trade_name_visible_overlay": "BIS CONTACT KIT TR BD 100ML*6 NLFR",
  "revision_date": "20/04/2026",
  "hazard_statements": "H225, H319, H336, EUH066",
  "hazard_statement_list": ["H225", "H319", "H336", "EUH066"],
  "status": "needs_review",
  "warnings": ["trade_name: trade name covered on 13 page(s) by ..."],
  "trade_name_candidates": ["BISON KIT TRANSPARANT"],
  "provenance": {
    "trade_name":        {"method": "rule", "evidence": "· Handelsnaam: BISON KIT TRANSPARANT"},
    "revision_date":     {"method": "rule", "evidence": "herzien op: 20.04.2026"},
    "hazard_statements": {"method": "rule", "evidence": "· 2.2 Etiketteringselementen ..."}
  },
  "llm": {"used": false}
}
```

`provenance` records, for each field, the method used (`rule` / `llm` / `none`) and the source snippet, so every value can be traced back to the document. When the LLM is called, `llm` holds the trigger, mode, model, options, raw answer, latency, `accepted` and `rejection_reason`.

### 4.5 Results

| File | Trade name | Revision date | Hazard statements | Status |
|---|---|---|---|---|
| 120636860 | Super Silicone Kitchen | 15/07/2026 | EUH208, EUH210 | needs_review |
| 123006278 | Kroon-Oil Fuel Optimix 2T | 21/07/2026 | H224, H304, H315, H336, H411 | ok |
| 128374293 | BISON KIT TRANSPARANT | 20/04/2026 | H225, H319, H336, EUH066 | needs_review |

Both `needs_review` flags are intentional. Each points to a decision that needs stakeholder input: the overlay trade name in both files, and EUH codes under "not applicable" in Super Silicone.

### 4.6 Logging, run information and tests

- **Logs:** one file per component and run, `logs/<step>_<run_id>.log`, in the format `timestamp | level | message`. The file always gets DEBUG level (everything); the console gets INFO (`-v` for DEBUG). `run_pipeline.sh` gives all three steps the same run id, so one run's logs belong together.
- **Run information** is written at the start of each log:
  - run id;
  - versions (Python, PyMuPDF);
  - input and output paths;
  - for the LLM: model, digest, temperature, seed and context window.
- **Tests** (`pytest`, 15 tests):
  - golden values for the three PDFs, checked by hand against the rendered pages, including overlay detection;
  - extraction units: date formats, print date vs revision date, the value-before-label layout, P-codes and section 3 codes excluded, the two-column layout with UFI;
  - LLM logic with a mocked client:
    - the garbled answer is grounded but rejected by post-validation;
    - names spanning two lines are rejected;
    - choose mode sends the correct `enum` and rejects the overlay;
    - an LLM answer that agrees with the rules is accepted;
    - a missing name is filled and flagged;
    - an invented name is rejected.
- **Environment:** Python 3.13, PyMuPDF 2.2, Linux. No GPU is needed for the rule-based path.

### 4.7 Known limitations and next steps

**Limitations:**
- No OCR, so scanned SDSs are logged but not processed.
- Overlay detection assumes a *white* mask. Coloured masks and image stamps are not detected.
- Headings must be numbered. Dates written with month names are not parsed. Labels cover NL/EN/DE only.
- Hazard codes are checked for format, not against the official CLP list.
- The LLM logic is unit-tested with a mocked client. It is not triggered on the samples in a normal run, and a live-model evaluation (`--force`) is not included in the sample logs.

**Next steps (by priority):**
1. Run `--force` with a live model on the samples and on a larger set, and report the accept/reject rates.
2. Add a config switch for the trade-name policy once stakeholders decide.
3. Add a CLP code whitelist and date parsing with month names.
4. Build a labelled evaluation set (100–200 SDSs from several suppliers). Measure precision and recall per field for rules alone versus rules plus LLM, and compare a 3B and a 7B model.
5. Add OCR (Tesseract/docTR) for scanned sheets.
6. Make output idempotent, keyed on `sha256`, for MDM import.

**Open questions for stakeholders:** see the "To confirm" column in §3.6 (A1–A3, A7–A9).
