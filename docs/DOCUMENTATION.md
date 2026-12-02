# Extracting product information from Safety Data Sheets (SDS) for master data import

## 1. Task Description

The company stocks technical products, including chemicals that may be classified as dangerous goods. If a warehouse incident happens, the fire department needs to know which products are present, in what quantities and where. To support this, product master data is combined with live inventory data.

This task covers a small part of that: building a reusable Python pipeline that extracts three attributes from SDS PDFs, ready for import into a master data management (MDM) system.

| Field | Definition | Source in SDS | Output format |
|---|---|---|---|
| **Trade name** | The commercial product name, exactly as written, in the original language. UFI and other product identifiers are excluded. | Section 1.1, *Product identifier* (`Handelsnaam`, `Trade name`, `Product name`) | String, unchanged |
| **Revision date** | Date of the latest SDS revision | Document header (`herzien op`, `Datum herziening`, `Revision date`) | `dd/mm/yyyy` |
| **Hazard statements** | H-codes (`H\d{3}`) and EUH-codes (`EUH\d{3}`) of the mixture | Section 2.2, *Label elements* (`Gevarenaanduidingen`, `Hazard statements`) | Comma-separated list |

**Input:** three real SDSs in Dutch, from two templates. Two were produced by Bolton (Bison/Griffon) with iText, and one by Kroon-Oil with Microsoft Word.

**Out of scope:** linking inventory, MDM integration, reporting and a user interface.

## 2. Methodology

The approach is **deterministic first, LLM as fallback**. All three fields follow the structure the regulation prescribes (REACH Annex II, CLP), so rules are accurate, fast, reproducible and auditable. That matters for data used in emergency response. An LLM is kept only for the one field that may need judgement, and it runs behind validation and grounding checks.

### 2.1 PDF preparation with PyMuPDF

**Text layer check.** All three PDFs have a real text layer, about 2,000+ characters per page, so OCR is not needed.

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

### 2.2 Section segmentation

The cleaned text of all pages is concatenated, and sections are cut using heading patterns:

| Section | Start | End |
|---|---|---|
| 1.1 | `^[\W\s]*1\.1\.?\s` | `^[\W\s]*1\.2\.?\s` |
| 2.2 | `^[\W\s]*2\.2\.?\s` | `^[\W\s]*2\.3\.?\s` or `RUBRIEK/SECTION/ABSCHNITT 3` |

- Segmenting the **concatenated** text matters because section 2.2 can cross a page break. In the BISON sheet, `EUH066` is on page 2.
- The patterns accept the leading bullets (`·`) and optional trailing dots (`2.2.`) used by both templates.
- Patterns and labels are kept in `config/labels.yaml` (NL/EN/DE), so a new language or supplier needs a config change, not a code change.

**Trade name inside 1.1.** The value after a trade-name label is extracted. Two layouts are supported: inline `Handelsnaam: value`, and two-column `Handelsnaam` followed by `: value` on the next line (Kroon). A trailing `UFI:` is stripped. The name repeated in page headers is used as a cross-check: if the candidates disagree, a warning is raised.

### 2.3 Revision date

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

### 2.4 Hazard statements

**Pattern:** `\b(EUH\d{3}|H\d{3}[A-Za-z]{0,2})\b`. This matches H- and EUH-codes, including suffixed codes such as `H361f` and `H360Fd`. P-codes are excluded by the pattern itself.

**Scope is restricted to section 2.2.** The other sections list the hazards of the *components* (2.1, section 3, section 16), not of the mixture:

| File | Codes anywhere in the document | Codes in 2.2 (returned) |
|---|---|---|
| 120636860 | 12 codes, incl. H314, H351, H318 | EUH208, EUH210 |
| 123006278 | H224, H315, H336, H304, H411, EUH066 | H224, H304, H315, H336, H411 |
| 128374293 | H225, H319, H336, EUH066, H361f, H400, H410, H317 | H225, H319, H336, EUH066 |

Codes are de-duplicated and keep the order they appear in the document.

**Edge case:** in Super Silicone, `Gevarenaanduidingen` reads *Niet van toepassing*, but `EUH208`/`EUH210` appear under *Aanvullende gegevens*. They are **included**, because the field definition explicitly covers `EUH\d{3}`, and a warning is raised.

### 2.5 LLM usage: validation and fallback

The rules in 2.1–2.4 are the primary extraction method. An LLM is used in two supporting roles:

1. **Validation.** After the rules run, the LLM extracts the same three fields independently, from the same sections of the clean text. The two results are compared field by field. Two methods that work differently and agree give much more confidence than either one alone. A disagreement points a reviewer to exactly one field.
2. **Fallback.** If the rules find no value for a field, the LLM's value is used, but only if it actually appears in the source text. The record is then flagged for review.

The rule value is never silently overwritten.

**Open-source model, run locally.**

| Setting | Value |
|---|---|
| Model | `qwen2.5:7b-instruct` (open weights, Apache 2.0 licence) |
| Runtime | Ollama, on the local machine |
| Temperature | 0: the model always picks its most likely token, so answers are strict and deterministic (no creative variation) |
| Seed | 42: fixes the remaining randomness, so repeated runs give the same answer |
| Context window | 4096 tokens |
| Input | Clean text from 2.1: document header (first 1,200 chars), section 1.1, section 2.2 |


The model is about 4.7 GB and runs on a normal laptop. If Ollama is not available, the pipeline still runs; the validation is logged as `not run` and the rule values are kept.

**Structured output with Pydantic.** The LLM must answer in a fixed structure, defined once as a Pydantic model (`SDSFields`). That one model is used in two ways:
- its JSON schema is passed to Ollama (`format=`), which constrains the answer to the three fields;
- the answer is parsed with `model_validate_json`, and the model's validators check the task's requirements.

| Field | Type | Pydantic validation (requirement from the task) |
|---|---|---|
| `trade_name` | `str \| None` | No UFI or other product identifiers: no pack size (`100ML`, `5L`), case quantity (`*6`) or language codes (`NLFR`) |
| `revision_date` | `str \| None` | Format `dd/mm/yyyy`, and a real date (31/02 is rejected) |
| `hazard_statements` | `list[str]` | Every code is `H\d{3}` (optional suffix, e.g. `H361f`) or `EUH\d{3}`, so P-codes are rejected |

An answer that fails validation is logged with the reason, and it is never used.

**Prompt based on the task requirements.** For each field, the prompt repeats the task description's three columns: **definition**, **where to find it** and **requirement**, in close to the same words. For example, for the trade name: *"the commercial name of the product, exactly as written. Exclude UFI and other product identifiers … section 1.1 'Product identifier' … extract the trade name without changing it, in the original language of the SDS."*

It adds the exclusions found in 2.3 and 2.4:

| Field | Added to the prompt |
|---|---|
| Revision date | Not the printing date (*Afdrukdatum*), the issue date (*Datum van uitgave*) or the date of a previous version |
| Hazard statements | Only section 2.2: no component codes (2.1, 3, 16), no P-codes; supplementary EUH codes count |
| All fields | Use only the given text, not your own knowledge; return null if a field is absent |

The **rule values are never included in the prompt**, so the LLM cannot simply copy them; its answer is a real second opinion.

So each requirement of the task is applied three times: in the rules, in the prompt and in the Pydantic validators.

**Comparison and outcome.**

| Rule vs LLM | Result | Effect |
|---|---|---|
| Same value (hazard codes compared as a set) | `agree` | None |
| Different value | `disagree` | Rule value kept, warning, status `needs_review` |
| Rule found nothing, LLM value is in the source text | `filled by LLM` (fallback) | LLM value used, warning, `needs_review` |
| Rule found nothing, LLM value is not in the source text | `disagree` | Nothing filled: an invented value is never used |
| Answer fails Pydantic validation | `invalid` | Rule values kept, warning, `needs_review` |

Each record gets an `llm_validation` field with the result per field. The log shows the prompt, the Pydantic schema, the LLM's raw answer and a rule-vs-LLM table.

**Why the LLM is not the primary extractor.** In an early test, the model was given the raw text with the overlay still in it. It returned `BISBISONCONTACTKIT TRANSPARANTKIT TR BD 100ML*6 NLFR`: two names mixed together, copied exactly from the input. A check that only asks "is it in the text?" would have accepted it. This shows that LLM output is only as good as its input, and why the design is set up this way:
- the LLM only receives the **clean** text from 2.1;
- the Pydantic validator rejects any trade name that contains product identifiers;
- the LLM's answers are compared with the rules instead of being trusted directly.

## 3. Known limitations

1. **Scanned PDFs.** If an SDS is an image without a text layer, PyMuPDF extracts little or no text. These documents need OCR (e.g. Tesseract or docTR) to recover the text first, after which the rules and the LLM can extract the fields as usual. An alternative is a vision-language model that reads the rendered page directly.

2. **Overlay detection.** Overlay detection assumes a *white* rectangle drawn over existing text. Masks in other colours, image-based stamps or overlays without hidden text underneath are not detected.

3. **Section segmentation.** Sections are found by numbered headings (`1.1`, `1.2`, `2.2`, `2.3`). If an SDS uses unnumbered or differently structured headings, the sections are not found. In that case the fields should be searched in the whole text, or extracted by the LLM from the first pages with a dedicated prompt (definition, location and requirement per field, as in 2.5), with its output still validated by Pydantic and checked against the source text.

4. **Languages.** Labels cover Dutch, English and (partly) German. SDSs in other languages, or with labels in several languages, need either new labels in the configuration of `extraction.py` or a multilingual model that can recognise the fields by meaning (e.g. "Nom commercial", "Nazwa handlowa"). The model used for validation, `qwen2.5:7b-instruct`, is multilingual, but its accuracy on other languages has not been tested.

5. **Hazard code check.** Codes are checked for format only, not against the official CLP list of H- and EUH-codes.

## 4. Discussion

The three sample SDSs follow the structure prescribed by REACH Annex II closely, so rule-based extraction is accurate, fast and auditable for them, and the LLM adds value mainly as an independent check. With a large and varied set of SDSs, the natural next step is to evaluate where each method works. Documents that follow the expected structure can provide a reference set: where the rules and the LLM agree, the value can be accepted with high confidence, and a sample of these, together with every disagreement, is checked by hand. Documents that do not follow the expected structure (unnumbered headings, other languages, scanned pages) need a separate, hand-labelled sample, because rule output is not available for them. On both sets, accuracy per field can be measured for the rules and for the LLM, along with how often a disagreement points to a real error. This shows, with evidence, for which kinds of documents the LLM can take over the extraction, and for which the rules should remain the primary method.
