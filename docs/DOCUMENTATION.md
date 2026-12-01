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
PDF ─► PDF preparation ─► section segmentation ─► field rules ─► validation ─► JSON / CSV
       (PyMuPDF)           (1.1, 2.2)              trade name      Pydantic      + logs
                                                   revision date       │
                                                   hazard codes        └─► LLM fallback (trade name only)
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
- Patterns and labels are kept in `config/labels.yaml` (NL/EN/DE), so a new language or supplier needs a config change, not a code change.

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

**When it runs.** Only for the trade name, and only when the rules find no value or find disagreeing candidates. On the three sample files the rules resolve every field, so the LLM is not triggered.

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
| Output | Constrained by a JSON schema: `{trade_name, evidence}` |

**Prompt design.** The prompt is a short role statement plus explicit rules:
- copy the name verbatim, in the original language, with no translation;
- exclude UFI codes, product codes, article numbers, pack sizes and SKU descriptions;
- return `null` if no name is present.

The rule-based candidates are passed in as context, and the model must return an `evidence` line taken from the source.

**Grounding check.** The answer is rejected unless it appears verbatim in the input text (after normalising whitespace and case).

**Lesson from testing: grounding is necessary but not sufficient.** When the model was given the *naive* text (`sort=True`, overlay not removed), it returned `BISBISONCONTACTKIT TRANSPARANTKIT TR BD 100ML*6 NLFR`. This is the interleaved line copied as-is. In that input the instructions "copy exactly" and "exclude identifiers" contradict each other, and the grounding check passes because the garbled string really is in the input. The conclusions:

1. LLM output quality is limited by extraction quality. The fallback must only receive the **cleaned** text, which is what the pipeline does.
2. A more robust design is to **choose rather than generate**. The model gets the separated candidates and selects one through a JSON-schema `enum`, so it cannot return a merged string.
3. Add **post-validation**: reject names that look like article descriptions (pack sizes `\d+ML`, multipliers `*\d+`, trailing language codes, long digit runs), and route them to `needs_review`.

Points 2 and 3 are planned hardening steps; see §4.7.

### 3.6 Decisions, assumptions and rationale

**Design decisions**

| # | Decision | Reason | Alternative considered |
|---|---|---|---|
| D1 | Rule-based extraction as the primary method | The fields follow a structure set by regulation (REACH Annex II, CLP). Rules are exact, reproducible, auditable and free, which matters for safety-critical data used in emergency response. | An LLM for every field: more flexible, but non-deterministic, harder to audit, and adds cost and latency. |
| D2 | LLM only as a fallback, and only for the trade name | The trade name is the only field that may need judgement, e.g. picking the commercial name among several candidates. | No LLM at all: simpler, but fails on non-standard layouts at scale. |
| D3 | No LLM for hazard statements | Codes have a fixed format and a regex finds them exactly. An LLM risks adding codes from its own knowledge or from component sections, dropping codes, or "correcting" suffixes. Checking its output would need the regex anyway. | An LLM to *locate* the section in unnumbered layouts. This is a future option; the codes would still come from the regex. |
| D4 | Detect overlays from the PDF drawing order (`seqno`) | The overlay is a structural PDF problem, not a language problem. Drawing order is objective, while text-only extraction mixes the two names. | Taking the name from page 2+ headers: that fails here, because the headers are covered too. An LLM on the raw text: it returned the interleaved string (§3.5). |
| D5 | Segment sections on the text of all pages concatenated | Sections cross page breaks (EUH066 in the BISON sheet is on page 2). | Per-page processing: misses continued sections. |
| D6 | Labels and section patterns in `config/labels.yaml` | A new language or supplier needs a config change, not a code change. | Hard-coded patterns: faster to write, harder to maintain. |
| D7 | Status `ok` / `needs_review` / `failed`, plus a per-field `provenance` | For master data, a flagged value is better than a silently wrong one. Provenance makes every value traceable to the source. | Output values only: smaller, but impossible to audit. |
| D8 | JSON as the primary output, CSV as a convenience | JSON keeps lists, warnings and provenance. CSV is easy to inspect or import. | A database: unnecessary for a prototype. |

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
├── config/labels.yaml          # multilingual labels and section patterns
├── src/sds_extractor/
│   ├── pdf_text.py             # PyMuPDF: clean text, overlay and invisible-text detection
│   ├── extract.py              # section segmentation + rule-based field extractors
│   ├── llm.py                  # optional Ollama fallback for the trade name (grounded)
│   ├── models.py               # Pydantic output schema and validation
│   ├── pipeline.py             # orchestration, status, JSON logging, run manifest
│   └── cli.py                  # Typer CLI: `sds-extract`
├── notebooks/01_explore_sds.ipynb   # step-by-step exploration behind the design
├── tests/                      # golden tests + unit tests for edge cases
├── data/                       # input PDFs (not committed)
├── output/                     # sds_extracted.json / .csv
└── logs/                       # run_<id>.jsonl + run_<id>_manifest.json
```

### 4.2 How to run

```bash
uv venv && source .venv/bin/activate
uv pip install -e ".[dev]"            # extras: llm (Ollama client), notebook (Jupyter, pandas)
cp /path/to/*.pdf data/

sds-extract data                      # rule-based run
sds-extract data --llm --model qwen2.5:7b-instruct   # with LLM fallback (Ollama running)
pytest                                # tests
```

The exit code is `1` if any document has `status = failed`.

### 4.3 Processing flow per document

1. `extract_pages()` builds the clean text per page and records dropped invisible spans and detected overlays.
2. `extract_trade_name()` reads section 1.1, applies the label rules and cross-checks against the page headers. If the extracted name is hidden by an overlay, the visible overlay text is kept in its own field and a warning is raised.
3. If `--llm` is set and the name is missing or ambiguous, `resolve_trade_name()` is called.
4. `extract_revision_date()` and `extract_hazard_statements()` run.
5. The record is validated by Pydantic: date format and hazard-code format.
6. Status is set:
   - `failed`: trade name or revision date missing;
   - `needs_review`: any warning raised;
   - `ok`: neither of the above.
7. An exception in one file is logged and that file is marked `failed`. The batch continues.

### 4.4 Output schema

One record per SDS, in `output/sds_extracted.json`. A flat CSV is also written for convenience.

```json
{
  "source_file": "assSDS-128374293.pdf",
  "trade_name": "BISON KIT TRANSPARANT",
  "trade_name_visible_overlay": "BIS CONTACT KIT TR BD 100ML*6 NLFR",
  "revision_date": "20/04/2026",
  "hazard_statements": "H225, H319, H336, EUH066",
  "hazard_statement_list": ["H225", "H319", "H336", "EUH066"],
  "status": "needs_review",
  "warnings": ["trade_name: trade name is visually covered on 13 page(s) by ..."],
  "provenance": {
    "trade_name": {"value": "...", "method": "rule", "evidence": "· Handelsnaam: BISON KIT TRANSPARANT"},
    "...": {}
  }
}
```

`provenance` records, for each field, the method used (`rule` / `llm` / `none`) and the source snippet. Every value can therefore be traced back to the document.

### 4.5 Results

| File | Trade name | Revision date | Hazard statements | Status |
|---|---|---|---|---|
| 120636860 | Super Silicone Kitchen | 15/07/2026 | EUH208, EUH210 | needs_review |
| 123006278 | Kroon-Oil Fuel Optimix 2T | 21/07/2026 | H224, H304, H315, H336, H411 | ok |
| 128374293 | BISON KIT TRANSPARANT | 20/04/2026 | H225, H319, H336, EUH066 | needs_review |

Both `needs_review` flags are intentional. Each points to a decision that needs stakeholder input: the overlay trade name in both files, and EUH codes under "not applicable" in Super Silicone.

### 4.6 Logging, run information and tests

- **`logs/run_<id>.jsonl`**: structured JSON log, one line per event. It records parsing statistics, detected overlays, each field's value, method and evidence, warnings, status and processing time per file.
- **`logs/run_<id>_manifest.json`**: run ID, tool version, git commit, Python and platform, LLM settings, and status counts.
- **Tests** (`pytest`, 10 tests):
  - golden values for the three PDFs, checked by hand against the rendered pages;
  - unit tests for: print date vs revision date, the value-before-label layout, P-codes and section 3 codes excluded, the two-column layout with UFI, overlay detection, and rejection of an ungrounded LLM answer (with a mocked client).
- **Environment:** Python 3.13, PyMuPDF 2.2, Linux. No GPU is needed for the rule-based path.

### 4.7 Known limitations and next steps

**Limitations:**
- No OCR, so scanned SDSs are logged but not processed.
- Overlay detection assumes a *white* mask. Coloured masks and image stamps are not detected.
- Headings must be numbered. Dates written with month names are not parsed. Labels cover NL/EN/DE only.
- Hazard codes are checked for format, not against the official CLP list.
- The LLM fallback was not triggered on the samples. The naive-text experiment showed the limits of grounding alone (§3.5).

**Next steps (by priority):**
1. Harden the LLM fallback: choose from candidates via a schema `enum`, add post-validation against identifier patterns, and require grounding to match a whole span or candidate.
2. Add a config switch for the trade-name policy once stakeholders decide.
3. Add a CLP code whitelist and date parsing with month names.
4. Build a labelled evaluation set (100–200 SDSs from several suppliers). Measure precision and recall per field for rules alone versus rules plus LLM, and compare a 3B and a 7B model.
5. Add OCR (Tesseract/docTR) for scanned sheets.
6. Make output idempotent, keyed on file hash, for MDM import.

**Open questions for stakeholders:** see the "To confirm" column in §3.6 (A1–A3, A7–A9).
