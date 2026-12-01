"""Component 3 - LLM validation of the extracted fields: notebook section 12.

After the rules, a local LLM (Ollama) extracts the same three fields independently from the
same sections of the clean text. The prompt carries the assignment's requirements, and a
Pydantic model enforces them on the output (structured output + validation). The LLM never
sees the rule values, so it cannot simply agree with them.

Per field, rule value vs LLM value:
  agree           nothing changes
  disagree        rule value kept, warning, status needs_review
  filled by LLM   rule found nothing, LLM value is present in the source text -> used, needs_review
  LLM invalid     output failed Pydantic validation -> logged, rule values kept, needs_review

Run on its own (with preparation + extraction) to see the log:   python src/llm_validation.py
"""
import json, logging, re

import pandas as pd
from pydantic import BaseModel, Field, ValidationError, field_validator

from extraction import DATE, HAZARD_CODE, get_section, parse_date
from pdf_preparation import short, table

log = logging.getLogger("llm_validation")

MODEL = "qwen2.5:7b-instruct"
OPTIONS = {"temperature": 0, "seed": 42, "num_ctx": 4096}
FIELDS = ["trade_name", "revision_date", "hazard_statements"]
# UFI, pack size (100ML, 5L), case quantity (*6), language codes at the end (NLFR)
PRODUCT_IDENTIFIER = r"\bUFI\b|\b\d+(?:[.,]\d+)?\s?(?:ML|L|KG|G)\b|\*\s?\d+\b|\b(?:NL|FR|DE|EN){2,3}$"


class SDSFields(BaseModel):
    """Structured output of the LLM; the validators are the assignment's requirements."""
    trade_name: str | None = Field(
        ..., description="Commercial name from section 1.1, exactly as written, in the original language, "
                         "without UFI or other product identifiers")
    revision_date: str | None = Field(..., description="Date of the latest SDS revision, format dd/mm/yyyy")
    hazard_statements: list[str] = Field(
        ..., description="H-codes (H + 3 digits) and EUH-codes (EUH + 3 digits) of the mixture from section 2.2, "
                         "in document order")

    @field_validator("trade_name")
    @classmethod
    def no_product_identifiers(cls, v):
        if v and re.search(PRODUCT_IDENTIFIER, v, re.I):
            raise ValueError(f"trade name contains a product identifier: {v!r}")
        return v

    @field_validator("revision_date")
    @classmethod
    def ddmmyyyy(cls, v):
        if v and not (re.fullmatch(r"\d{2}/\d{2}/\d{4}", v) and parse_date(v)):
            raise ValueError(f"revision date is not a valid dd/mm/yyyy date: {v!r}")
        return v

    @field_validator("hazard_statements")
    @classmethod
    def hazard_code_format(cls, v):
        bad = [c for c in v if not re.fullmatch(r"H\d{3}[A-Za-z]{0,2}|EUH\d{3}", c)]
        if bad:
            raise ValueError(f"not in the format H{{3 digits}} or EUH{{3 digits}}: {bad}")
        return v


PROMPT = """You extract product information from a Safety Data Sheet (SDS) for import into a master data system.
Extract the three fields below from the SDS text. Follow the requirements strictly.

1. trade_name
   - Definition: the commercial name of the product, exactly as written. Exclude UFI and other product identifiers.
   - Where: section 1.1 "Product identifier", usually labelled "Trade name", "Product name" or "Handelsnaam".
   - Requirement: extract the trade name without changing it, in the original language of the SDS.
     Do not translate it, correct it or change its casing. Leave out product codes, article numbers and pack sizes.

2. revision_date
   - Definition: the date of the latest SDS revision.
   - Where: usually in the document header, labelled "Revision date", "Date of revision", "Revisiedatum",
     "herzien op" or "Datum herziening".
   - It is NOT the printing date ("Afdrukdatum"), the issue date ("Datum van uitgave") or the date of a previous
     version ("Vervangt versie van", "Datum van de vorige versie").
   - Requirement: return it in the format dd/mm/yyyy (e.g. 21-7-2026 becomes 21/07/2026).

3. hazard_statements
   - Definition: the hazard codes of the mixture, in the format H followed by 3 digits (e.g. H225) or EUH followed
     by 3 digits (e.g. EUH066). Keep a letter suffix if it is written (e.g. H361f).
   - Where: section 2.2 "Label elements", under "Hazard statements" or "Gevarenaanduidingen". Supplementary EUH
     statements in section 2.2 count too.
   - Only section 2.2: not the codes of individual components (sections 2.1, 3, 16). No P-codes.
   - Requirement: the list of codes, in the order they appear.

Use null (or an empty list) if a field is not in the text. Use only the text below; do not use your own knowledge.

SDS header:
<<<
{header}
>>>

Section 1.1:
<<<
{section_1_1}
>>>

Section 2.2:
<<<
{section_2_2}
>>>"""


def build_prompt(text):
    return PROMPT.format(header=text[:1200], section_1_1=get_section(text, "1.1") or "(not found)",
                         section_2_2=(get_section(text, "2.2") or "(not found)")[:2500])


def ask_llm(client, text):
    """Returns (SDSFields or None, raw answer, validation error or None)."""
    raw = client.generate(model=MODEL, prompt=build_prompt(text), format=SDSFields.model_json_schema(),
                          options=OPTIONS)["response"]
    try:
        return SDSFields.model_validate_json(raw), raw, None
    except ValidationError as e:
        return None, raw, "; ".join(err["msg"] for err in e.errors())


def in_source(field, value, text):
    """Is an LLM value present in the source text? (used before filling a missing rule value)"""
    if field == "trade_name":
        sec = get_section(text, "1.1") or text
        return any(" ".join(value.split()) in " ".join(line.split()) for line in sec.splitlines())
    if field == "revision_date":
        return parse_date(value) in {parse_date(d) for d in re.findall(DATE, text)}
    return set(value) <= set(HAZARD_CODE.findall(get_section(text, "2.2") or ""))


def compare(record, llm, text):
    """Compares rule and LLM values per field and updates the record. Returns rows for the log table."""
    rows = []
    for field in FIELDS:
        rule = record[field]
        llm_value = getattr(llm, field)
        if field == "hazard_statements":
            rule, llm_shown = [c for c in rule.split(", ") if c], ", ".join(llm_value)
            same = set(rule) == set(llm_value)          # same codes; order is not a disagreement
        else:
            llm_shown, same = llm_value, rule == llm_value
        if same:
            result = "agree"
        elif not rule and llm_value and in_source(field, llm_value, text):
            result = "filled by LLM"
            record[field] = llm_shown
            record["warnings"].append(f"{field} filled by LLM ({llm_shown!r}); confirm")
        else:
            result = "disagree"
            record["warnings"].append(f"LLM disagrees on {field}: rule={record[field]!r}, LLM={llm_shown!r}")
        rows.append({"file": short(record["source_file"]), "field": field,
                     "rule": ", ".join(rule) if isinstance(rule, list) else rule, "llm": llm_shown, "result": result})
    return rows


def validate_record(record, text, client):
    name = record["source_file"]
    try:
        llm, raw, error = ask_llm(client, text)
    except Exception as exc:
        log.error(f"[{name}] LLM call failed: {exc}")
        record["llm_validation"] = f"not run: {exc}"
        return []
    log.info(f"[{name}] LLM structured output:\n{raw}")
    if error:
        log.warning(f"[{name}] LLM output failed Pydantic validation: {error}")
        record["warnings"].append(f"LLM output invalid ({error})")
        record["llm_validation"] = f"invalid: {error}"
        rows = []
    else:
        rows = compare(record, llm, text)
        record["llm_validation"] = {r["field"]: r["result"] for r in rows}
    if record["trade_name"] and record["revision_date"]:
        record["status"] = "needs_review" if record["warnings"] else "ok"
    return rows


def validate_all(records, prepared):
    """Runs notebook step 12 on all records and logs the rule-vs-LLM comparison."""
    log.info(f"## 12. LLM validation of the extracted fields\nmodel={MODEL}, options={OPTIONS}")
    log.info("Pydantic output schema:\n" + json.dumps(SDSFields.model_json_schema(), indent=2))
    log.info("Prompt template:\n" + PROMPT)
    client = get_client()
    if client is None:
        for r in records:
            r["llm_validation"] = "not run: Ollama not available"
        log.warning("LLM validation skipped for all records; rule values kept")
        return records

    rows = []
    for r in records:
        rows += validate_record(r, prepared[r["source_file"]]["text"], client)
    if rows:
        log.info("## 12. Rule vs LLM\n" + table(pd.DataFrame(rows)))
    log.info("## 12. Status after validation\n" + table(pd.DataFrame(
        [{"file": short(r["source_file"]), "status": r["status"], "warnings": len(r["warnings"])} for r in records])))
    for r in records:
        for w in r["warnings"]:
            if w.startswith("LLM") or "filled by LLM" in w:
                log.warning(f"[{r['source_file']}] {w}")
    return records


def get_client():
    try:
        import ollama
        info = ollama.show(MODEL)
        log.info(f"Ollama model {MODEL}: {info.get('details')}")
        return ollama
    except Exception as exc:
        log.error(f"Ollama or model {MODEL!r} not available: {exc}")
        return None


if __name__ == "__main__":
    from pdf_preparation import DATA, prepare_all, setup_logging
    from extraction import extract_all
    setup_logging("llm_validation.py")
    for quiet in ("pdf_preparation", "extraction"):                  # show only this component
        logging.getLogger(quiet).setLevel(logging.ERROR)
    prepared = prepare_all(sorted(DATA.glob("*.pdf")))
    validate_all(extract_all(prepared), prepared)
