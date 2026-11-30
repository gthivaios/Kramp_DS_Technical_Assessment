# SDS extractor

A small Python pipeline that extracts **trade name**, **revision date** and **hazard statements (section 2.2)** from Safety Data Sheet PDFs. The output is JSON/CSV for import into a master data management system.

## Quick start

```bash
uv venv && source .venv/bin/activate          # or python -m venv .venv
uv pip install -e ".[dev]"                    # add ,llm for the optional Ollama fallback
# put the PDFs in data/
sds-extract data                              # -> output/sds_extracted.{json,csv}, logs/run_*.jsonl
pytest                                        # golden + unit tests
```

Exploration notebook (step-by-step walk through the PDFs, with the findings that drove the design):

```bash
uv pip install -e ".[notebook]"
jupyter lab notebooks/01_explore_sds.ipynb
```

Optional LLM fallback (only used for ambiguous trade names):

```bash
ollama pull qwen2.5:7b-instruct
uv pip install -e ".[llm]"
sds-extract data --llm --model qwen2.5:7b-instruct
```

The exit code is 1 if any document has `status = failed`.

## How it works

```
PDF ─► pdf_text.py ─► extract.py ─► (llm.py, optional) ─► models.py ─► JSON / CSV
       clean text      sections +     trade name only       Pydantic
       + overlays      rules          when ambiguous        validation
```

1. **Text extraction (PyMuPDF).** The text is read in content-stream order, so label/value pairs stay together. Drawing order (`seqno`) is used to detect *overlays*: a white rectangle drawn over existing text with new text written on top. Overlay text is removed from the main text and reported separately. White text with nothing coloured behind it is treated as invisible and dropped. White headings on dark bars are kept.
2. **Section segmentation.** Regexes find `1.1`→`1.2` and `2.2`→`2.3`/`SECTION 3`. They work on the concatenated text of all pages, because section 2.2 often continues on page 2 (e.g. EUH066 in the BISON sheet).
3. **Field rules.** Labels are multilingual and live in `config/labels.yaml`.
   - *Trade name*: the value after `Handelsnaam/Trade name/Product name` inside 1.1. Handles `Label: value` and two-column `Label\n: value` layouts. A trailing UFI is stripped.
   - *Revision date*: matches `herzien op: 15.07.2026`, `Datum herziening: 21-7-2026` and `21-7-2026 (Datum herziening)`. Print, issue and "supersedes" dates are never used. Dates are parsed day-first and output as `dd/mm/yyyy`. If dates conflict, the most frequent is chosen and a warning is raised.
   - *Hazard statements*: `H\d{3}` (optionally with a suffix such as `H361f`) and `EUH\d{3}`, taken **only from 2.2**. P-codes and component codes from 2.1/section 3 are excluded. Codes are de-duplicated and keep document order.
4. **Optional LLM** (`llm.py`). This runs only when the trade-name rule finds nothing or finds disagreeing candidates. It uses a local model via Ollama with temperature 0, JSON-schema constrained output and a fixed seed. Only section 1.1 is sent. A **grounding check** rejects any answer that does not appear verbatim in the source text.
5. **Validation and status.** Pydantic checks the date format and the hazard-code format. Each record has `status` = `ok` / `needs_review` (any warning) / `failed` (missing mandatory field), plus `warnings` and per-field `provenance` (method and evidence snippet).

## Output schema (`output/sds_extracted.json`)

| field | example |
|---|---|
| `source_file` | `assSDS-128374293.pdf` |
| `trade_name` | `BISON KIT TRANSPARANT` |
| `trade_name_visible_overlay` | `BIS CONTACT KIT TR BD 100ML*6 NLFR` |
| `revision_date` | `20/04/2026` |
| `hazard_statements` | `H225, H319, H336, EUH066` |
| `hazard_statement_list` | `["H225", "H319", "H336", "EUH066"]` |
| `status`, `warnings`, `provenance` | review and audit trail |

## Results on the three samples

| file | trade name | revision | hazard statements | status |
|---|---|---|---|---|
| 120636860 | Super Silicone Kitchen | 15/07/2026 | EUH208, EUH210 | needs_review |
| 123006278 | Kroon-Oil Fuel Optimix 2T | 21/07/2026 | H224, H304, H315, H336, H411 | ok |
| 128374293 | BISON KIT TRANSPARANT | 20/04/2026 | H225, H319, H336, EUH066 | needs_review |

The expected values were checked by hand against the PDFs (rendered pages and text layer) and are pinned in `tests/expected.json`.

## Decisions and assumptions

- **Distributor overlay on the trade name (the main finding).** In the two Bolton (Bison/Griffon) sheets, every page has the manufacturer's trade name covered by a white box, with the distributor's article description written on top (e.g. `BIS CONTACT KIT TR BD 100ML*6 NLFR`). A naive extractor returns a mix of both.
  - *Decision:* `trade_name` holds the manufacturer's commercial name from the text layer. The visible overlay is kept in `trade_name_visible_overlay`, and the record is flagged `needs_review`.
  - *Reason:* the overlay contains pack size, case quantity and language variant, i.e. "other product identifiers" that the spec says to exclude. The distributor's description already exists in their own item master. **This is the first thing to confirm with stakeholders.**
- **EUH codes are included**, because the spec defines the format as `H\d{3}` or `EUH\d{3}`. They are included even when they sit under "Aanvullende gegevens" and "Gevarenaanduidingen" says *Niet van toepassing* (Super Silicone). In that case a warning is raised.
- **Suffixed codes** (`H360Fd`, `H361f`) are kept as written rather than truncated to three digits.
- **Revision date** means the explicit revision label. The print date is never used as a fallback; if no revision label is found, the field is empty and the status is `failed`.
- **Rules before LLM.** All three fields follow fixed SDS structure (Regulation 1907/2006 Annex II), so rules are deterministic, fast, free and testable. The LLM is kept for the one field where judgement may be needed, behind a grounding check.

## Known limitations

- No OCR: scanned PDFs produce little text and are logged as such.
- The section regexes assume numbered headings (`2.2`). Unnumbered or heavily non-standard layouts would need the LLM path for every field.
- Overlay detection assumes a *white* masking rectangle. Masks in other colours, or image-based stamps, are not detected.
- Dates with month names (`15 July 2026`) are not parsed yet.
- Labels are configured for NL/EN/DE only.
- Hazard codes are not checked against the official CLP code list.
- The LLM fallback was not triggered on the samples, because the rules resolved all three. Its prompt and grounding check are unit-tested with a mocked client, not against a live model.

## Questions for stakeholders before production

1. Trade name: manufacturer name (text layer) or the distributor overlay? Should the overlay go to a separate MDM field?
2. Should EUH codes, especially supplementary ones such as EUH208/EUH210, go in the same field as H-codes?
3. Should suffixed codes (`H361f`) be kept as written, or normalised?
4. When several SDS versions or languages exist per article, which one wins? How is the SDS→article link made (file name, the article number in the overlay header)?
5. What should happen to `needs_review` records: a human review queue, or import with a flag?

## Run details

- **Platform:** Python 3.13, PyMuPDF 2.2, Linux. The rule-based run needs no GPU and takes about 1 s for 3 files.
- **Model:** none needed for the submitted results (rule path). For the optional fallback: `qwen2.5:7b-instruct` via Ollama, `temperature=0`, `num_ctx=4096`, `seed=42`, JSON-schema `format`.
- **Prompt design:** a short instruction plus explicit rules (copy verbatim, original language, exclude UFI/codes/pack sizes, null if absent). It includes the rule-based candidates and section 1.1 only, and asks for an `evidence` line. See `src/sds_extractor/llm.py`.
- **Run artefacts:** `logs/run_<id>.jsonl` (structured JSON log per step and field, including the evidence snippet), `logs/run_<id>_manifest.json` (versions, git commit, settings, status counts).

## Use of AI assistants

An AI coding assistant (Claude) was used to inspect the PDFs, scaffold the code and draft this README. Verification:
- expected values compared by hand against the rendered pages;
- the overlay finding confirmed by rendering page 1 and inspecting drawing order;
- the golden tests pin the results;
- unit tests cover the edge cases (print vs revision date, value-before-label layout, P-codes and section 3 excluded, two-column layout with UFI, LLM grounding).

## Next steps (beyond the time box)

1. A config switch for the trade-name policy once stakeholders decide.
2. A CLP code whitelist and date parsing with month names.
3. LLM path for all fields as a fallback when sections are not found. Evaluate it on a larger labelled SDS set (precision/recall per field), and compare a 3B and a 7B model.
4. OCR (Tesseract/docTR) for scanned sheets.
5. Idempotent output keyed on file hash, ready for the MDM import.
