"""Component 3 - LLM fallback for the trade name (Ollama, local): notebook section 12.

Run on its own (with preparation + extraction) to see the log:   python src/llm_fallback.py

Used only when the rules found no trade name, or found disagreeing candidates
(or for every record when FORCE = True). Safeguards:
  1. clean text only (overlays removed in component 1)
  2. choose, don't generate: with 2+ candidates the JSON schema allows only those (enum)
  3. grounding: answer must be a candidate, or appear within one line of section 1.1
  4. post-validation: reject answers that look like article descriptions
  5. rules win: the LLM only fills a missing name, and that record goes to needs_review
"""
import json, logging, re

from extraction import get_section

log = logging.getLogger("llm_fallback")

MODEL = "qwen2.5:7b-instruct"
OPTIONS = {"temperature": 0, "seed": 42, "num_ctx": 4096}
FORCE = False     # True = ask the LLM for every record (evaluation)

IDENTIFIER_PATTERNS = {"pack size": r"\b\d+(?:[.,]\d+)?\s?(?:ML|L|KG|G)\b", "multiplier": r"\*\s?\d+\b",
                       "language codes": r"\b(?:NL|FR|DE|EN|ES|IT){2,3}$", "article number": r"\b\d{6,}\b",
                       "UFI": r"\bUFI\b"}

RULES = """The trade name is the commercial name of the product as written by the manufacturer, in the original language.
It is NOT a UFI code, an article number, or an article description with pack size (100ML, 5L), case quantity (*6) or language codes (NLFR)."""

PROMPT_CHOOSE = """Which candidate is the TRADE NAME of the product in this Safety Data Sheet (section 1.1)?
{rules}

Candidates:
{candidates}

Section 1.1:
<<<
{section}
>>>
Return the candidate exactly as listed, or null if none is a trade name, with a one-sentence reason."""

PROMPT_EXTRACT = """Return the TRADE NAME of the product from this Safety Data Sheet section 1.1.
{rules}
Copy it exactly. Return null if there is none. "evidence" = the exact line containing it.

<<<
{section}
>>>"""


def looks_like_identifier(name):
    return next((k for k, p in IDENTIFIER_PATTERNS.items() if re.search(p, name, re.I)), None)


def is_grounded(answer, candidates, section):
    norm = lambda s: " ".join(s.split()).lower()
    if candidates:
        return answer in candidates
    return any(norm(answer) in norm(line) for line in section.splitlines())   # within ONE line


def validate(answer, candidates, section):
    """Returns the rejection reason, or None if the answer is acceptable."""
    if not answer:
        return "model returned null"
    if not is_grounded(answer, candidates, section):
        return "not grounded in the source text"
    kind = looks_like_identifier(answer)
    return f"looks like a product identifier ({kind})" if kind else None


def needs_llm(record):
    if not record["trade_name"]:
        return "trade name missing"
    if len(record["trade_name_candidates"]) > 1:
        return "candidates disagree"
    return "forced" if FORCE else None


def resolve_trade_name(record, text, client):
    name = record["source_file"]
    reason = needs_llm(record)
    if not reason:
        log.info(f"[{name}] LLM not needed; rule value {record['trade_name']!r} kept")
        return record

    section = (get_section(text, "1.1") or text)[:3000]
    candidates = [c for c in dict.fromkeys(record["trade_name_candidates"] + [record["trade_name_visible_overlay"]]) if c]
    if len(candidates) >= 2:
        mode, prompt = "choose", PROMPT_CHOOSE.format(rules=RULES, candidates="\n".join(f"- {c}" for c in candidates), section=section)
        schema = {"type": "object", "properties": {"trade_name": {"enum": candidates + [None]}, "reason": {"type": "string"}},
                  "required": ["trade_name", "reason"]}
    else:
        candidates, mode = [], "extract"
        prompt = PROMPT_EXTRACT.format(rules=RULES, section=section)
        schema = {"type": "object", "properties": {"trade_name": {"type": ["string", "null"]}, "evidence": {"type": "string"}},
                  "required": ["trade_name", "evidence"]}
    log.info(f"[{name}] LLM needed ({reason}); mode={mode}, model={MODEL}, options={OPTIONS}")
    log.info(f"[{name}] prompt:\n{prompt}")

    if client is None:
        log.error(f"[{name}] Ollama not available; trade name left as is")
        return record
    answer = json.loads(client.generate(model=MODEL, prompt=prompt, format=schema, options=OPTIONS)["response"])
    log.info(f"[{name}] LLM answer: {answer}")

    llm_name, rule_name = answer.get("trade_name"), record["trade_name"]
    rejection = validate(llm_name, candidates, section)
    if rejection:
        log.warning(f"[{name}] LLM answer {llm_name!r} rejected: {rejection}")
        record["warnings"].append(f"LLM answer {llm_name!r} rejected ({rejection})")
    elif not rule_name:
        log.info(f"[{name}] LLM fills the missing trade name: {llm_name!r}")
        record["trade_name"] = llm_name
        record["warnings"].append("trade name filled by LLM; confirm")
    elif llm_name == rule_name:
        log.info(f"[{name}] LLM agrees with the rule value")
    else:
        log.warning(f"[{name}] LLM chose {llm_name!r}, rule value {rule_name!r} kept")
        record["warnings"].append(f"LLM disagrees with rule value (chose {llm_name!r})")

    if record["trade_name"] and record["revision_date"]:
        record["status"] = "needs_review" if record["warnings"] else "ok"
    log.info(f"[{name}] final trade_name = {record['trade_name']!r}, status = {record['status']}")
    return record


def resolve_all(records, prepared):
    """Runs notebook step 12 on all records; contacts Ollama only if a record needs it."""
    log.info("## 12. LLM on the ambiguous field")
    client = get_client() if any(needs_llm(r) for r in records) else None
    for r in records:
        resolve_trade_name(r, prepared[r["source_file"]]["text"], client)
    return records


def get_client():
    try:
        import ollama
        ollama.show(MODEL)
        return ollama
    except Exception as exc:
        log.error(f"Ollama or model {MODEL!r} not available: {exc}")
        return None


if __name__ == "__main__":
    from pdf_preparation import DATA, prepare_all, setup_logging
    from extraction import extract_all
    setup_logging("llm_fallback.py")
    for quiet in ("pdf_preparation", "extraction"):                  # show only this component
        logging.getLogger(quiet).setLevel(logging.ERROR)
    prepared = prepare_all(sorted(DATA.glob("*.pdf")))
    resolve_all(extract_all(prepared), prepared)
