"""Optional LLM fallback for the trade name (the only field that needs judgement).

Called only when the rule-based extractor finds nothing or conflicting
candidates. Local model via Ollama, temperature 0, JSON-schema constrained
output, and a grounding check: the answer must appear verbatim in the input.
"""
from __future__ import annotations

import json
import logging
import re

log = logging.getLogger(__name__)

DEFAULT_MODEL = "qwen2.5:7b-instruct"
OPTIONS = {"temperature": 0, "num_ctx": 4096, "seed": 42}

SCHEMA = {
    "type": "object",
    "properties": {
        "trade_name": {"type": ["string", "null"]},
        "evidence": {"type": "string"},
    },
    "required": ["trade_name", "evidence"],
}

PROMPT = """You extract data from Safety Data Sheets (SDS).
Return the TRADE NAME of the product from section 1.1 "Product identifier".

Rules:
- Copy the trade name EXACTLY as written, in the original language. Do not translate or fix casing.
- Exclude UFI codes, product codes, article numbers, pack sizes and SKU descriptions.
- If several candidates are given, choose the one that is the product's commercial name.
- If no trade name is present, return null.
- "evidence" must be the exact line from the text that contains the name.

Candidates found by rules: {candidates}

Section 1.1 text:
\"\"\"
{section}
\"\"\"
"""


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def resolve_trade_name(
    section_text: str, candidates: list[str], model: str = DEFAULT_MODEL
) -> tuple[str | None, str | None]:
    try:
        import ollama
    except ImportError:
        log.warning("ollama package not installed; LLM fallback skipped")
        return None, None

    prompt = PROMPT.format(candidates=candidates or "none", section=section_text[:3000])
    try:
        resp = ollama.generate(model=model, prompt=prompt, format=SCHEMA, options=OPTIONS)
    except Exception as exc:  # server down, model missing, ...
        log.warning("LLM call failed: %s", exc)
        return None, None

    data = json.loads(resp["response"])
    name = data.get("trade_name")
    log.info("llm answer", extra={"llm_model": model, "llm_raw": data})
    if name and _norm(name) not in _norm(section_text):
        log.warning("LLM answer not grounded in source text; rejected: %r", name)
        return None, None
    return name, data.get("evidence")
