"""
Component 3 - LLM fallback for the trade name.

Reads output/extracted.json (from extraction.py) and asks a local LLM (Ollama)
only for records where the rules could not settle the trade name:
  * no trade name found, or
  * the rule-based candidates disagree,
  * or every record when --force is given (evaluation mode).

Design (lessons from testing, see docs/DOCUMENTATION.md §3.5):
  1. CHOOSE, don't generate. With two or more candidates (rule values and the
     visible overlay), the JSON schema restricts the answer to one of them (enum),
     so the model cannot merge two names. Otherwise it extracts from section 1.1.
  2. Only CLEAN text is sent (overlays removed by pdf_preparation.py).
  3. Grounding: the answer must be a listed candidate, or appear within one line
     of the section text. Grounding proves "not invented", not "correct", so:
  4. Post-validation rejects answers that look like article descriptions
     (pack sizes, multipliers, language codes, long digit runs, UFI).
  5. The rule value always wins. An accepted LLM value only fills a missing name,
     and is marked needs_review. A disagreement is logged and flagged.

Usage:
    python src/llm_fallback.py --input output/extracted.json --prepared prepared \
        --output output --logs logs --model qwen2.5:7b-instruct [--force] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from extraction import get_section, write_outputs  # noqa: E402

STEP = "llm_fallback"
log = logging.getLogger(STEP)

DEFAULT_MODEL = "qwen2.5:7b-instruct"
OPTIONS = {"temperature": 0, "seed": 42, "num_ctx": 4096}
MAX_SECTION_CHARS = 3000

# Answers matching any of these look like article descriptions, not trade names
IDENTIFIER_PATTERNS = {
    "pack size": r"\b\d+(?:[.,]\d+)?\s?(?:ML|L|LTR|KG|G|GR)\b",
    "multiplier": r"\*\s?\d+\b|\bx\s?\d+\b",
    "language codes": r"\b(?:NL|FR|DE|EN|ES|IT|PL){2,3}$",
    "long digit run": r"\b\d{6,}\b",
    "UFI": r"\bUFI\b",
}

PROMPT_CHOOSE = """You are extracting master data from a Safety Data Sheet (SDS).

Task: decide which candidate is the TRADE NAME of the product (section 1.1 "Product identifier").

The trade name is the commercial name of the product as written by the manufacturer, in the original language of the SDS.
It is NOT:
- a UFI code or a product/article number,
- an article or SKU description with pack size (e.g. 100ML, 5L), case quantity (e.g. *6, x12) or language codes (e.g. NLFR).

Candidates:
{candidates}

Section 1.1 for context:
<<<
{section}
>>>

Return the chosen candidate exactly as listed, or null if none of them is a trade name. Give a one-sentence reason."""

PROMPT_EXTRACT = """You are extracting master data from a Safety Data Sheet (SDS).

Task: return the TRADE NAME of the product from section 1.1 "Product identifier".

Rules:
- Copy the name exactly as written, in the original language. Do not translate or change casing.
- Exclude UFI codes, product/article numbers, pack sizes, case quantities and language codes.
- If there is no trade name, return null.
- "evidence" must be the exact line that contains the name.

Section 1.1:
<<<
{section}
>>>"""


def setup_logging(log_dir: Path, run_id: str, verbose: bool) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"{STEP}_{run_id}.log"
    fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s")
    fh = logging.FileHandler(path, encoding="utf-8")
    fh.setFormatter(fmt)
    fh.setLevel(logging.DEBUG)
    ch = logging.StreamHandler(sys.stderr)
    ch.setFormatter(fmt)
    ch.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.setLevel(logging.DEBUG)
    log.handlers[:] = [fh, ch]
    return path


def _norm(s: str) -> str:
    return " ".join(s.split()).lower()


# ------------------------------------------------------------------------- checks
def looks_like_identifier(name: str) -> str | None:
    """Return the name of the first identifier pattern that matches, else None."""
    for label, pat in IDENTIFIER_PATTERNS.items():
        if re.search(pat, name, re.I):
            return label
    return None


def is_grounded(answer: str, candidates: list[str], section: str) -> bool:
    if candidates:
        return answer in candidates
    # must sit within ONE line, so names merged across lines are rejected
    return any(_norm(answer) in _norm(line) for line in section.splitlines())


def validate(answer: str | None, candidates: list[str], section: str) -> str | None:
    """Return a rejection reason, or None if the answer is acceptable."""
    if not answer:
        return "model returned null"
    if not is_grounded(answer, candidates, section):
        return "not grounded in the source text"
    kind = looks_like_identifier(answer)
    if kind:
        return f"looks like a product identifier ({kind})"
    return None


# -------------------------------------------------------------------------- model
def build_request(record: dict, section: str) -> tuple[str, str, dict, list[str]]:
    cands = list(dict.fromkeys(
        [*record.get("trade_name_candidates", []), record.get("trade_name_visible_overlay")]
    ))
    cands = [c for c in cands if c]
    if len(cands) >= 2:       # a real choice; with 0-1 candidates let the model extract
        listing = "\n".join(f"- {c}" for c in cands)
        prompt = PROMPT_CHOOSE.format(candidates=listing, section=section)
        schema = {"type": "object",
                  "properties": {"trade_name": {"enum": [*cands, None]}, "reason": {"type": "string"}},
                  "required": ["trade_name", "reason"]}
        return "choose", prompt, schema, cands
    prompt = PROMPT_EXTRACT.format(section=section)
    schema = {"type": "object",
              "properties": {"trade_name": {"type": ["string", "null"]}, "evidence": {"type": "string"}},
              "required": ["trade_name", "evidence"]}
    return "extract", prompt, schema, []


def call_llm(client, model: str, prompt: str, schema: dict) -> tuple[dict, int]:
    t0 = time.perf_counter()
    resp = client.generate(model=model, prompt=prompt, format=schema, options=OPTIONS)
    ms = round((time.perf_counter() - t0) * 1000)
    return json.loads(resp["response"]), ms


def needs_llm(record: dict, force: bool) -> str | None:
    if not record.get("trade_name"):
        return "trade name missing"
    if len(record.get("trade_name_candidates", [])) > 1:
        return "candidates disagree"
    if force:
        return "forced (evaluation mode)"
    return None


# ---------------------------------------------------------------------- per record
def process(record: dict, prepared_dir: Path, client, model: str, force: bool, dry_run: bool) -> dict:
    f = record["source_file"]
    record = {**record, "warnings": list(record.get("warnings", []))}
    reason = needs_llm(record, force)
    if not reason:
        log.info(f"[{f}] LLM not needed - rule value {record.get('trade_name')!r} kept")
        record["llm"] = {"used": False}
        return record

    prepared = json.loads((prepared_dir / f"{Path(f).stem}.json").read_text(encoding="utf-8"))
    text = "\n".join(p["text"] for p in prepared["pages"])
    section = (get_section(text, "1.1") or text)[:MAX_SECTION_CHARS]

    mode, prompt, schema, cands = build_request(record, section)
    log.info(f"[{f}] LLM needed: {reason}; mode={mode}")
    log.debug(f"[{f}] prompt:\n{prompt}")
    log.debug(f"[{f}] schema: {json.dumps(schema, ensure_ascii=False)}")
    info = {"used": True, "trigger": reason, "mode": mode, "model": model, "options": OPTIONS}

    if dry_run or client is None:
        log.info(f"[{f}] dry run / no client - LLM not called")
        record["llm"] = {**info, "called": False}
        return record

    try:
        answer, ms = call_llm(client, model, prompt, schema)
    except Exception as exc:
        log.error(f"[{f}] LLM call failed: {exc}")
        record["llm"] = {**info, "called": False, "error": str(exc)}
        record["warnings"].append(f"llm: call failed ({exc})")
        return record

    name = answer.get("trade_name")
    log.info(f"[{f}] LLM raw answer ({ms} ms): {json.dumps(answer, ensure_ascii=False)}")
    rejection = validate(name, cands, section)
    info.update({"called": True, "answer": answer, "latency_ms": ms,
                 "accepted": rejection is None, "rejection_reason": rejection})

    rule_value = record.get("trade_name")
    if rejection:
        log.warning(f"[{f}] LLM answer {name!r} rejected: {rejection}")
        record["warnings"].append(f"llm: answer {name!r} rejected ({rejection})")
    elif not rule_value:
        log.info(f"[{f}] LLM fills missing trade name: {name!r} (marked needs_review)")
        record["trade_name"] = name
        record["provenance"]["trade_name"] = {"method": "llm", "evidence": answer.get("evidence") or answer.get("reason")}
        record["warnings"].append("llm: trade name filled by LLM; confirm")
    elif _norm(name) == _norm(rule_value):
        log.info(f"[{f}] LLM agrees with rule value {rule_value!r}")
    else:
        log.warning(f"[{f}] LLM chose {name!r} but rule value is {rule_value!r}; rule value kept")
        record["warnings"].append(f"llm: disagrees with rule value (LLM chose {name!r})")

    if record["warnings"] and record.get("status") == "ok":
        record["status"] = "needs_review"
    if record.get("trade_name") and record.get("revision_date") and record.get("status") == "failed":
        record["status"] = "needs_review"
    log.info(f"[{f}] final trade_name = {record.get('trade_name')!r}; status = {record['status']}")
    record["llm"] = info
    return record


def get_client(model: str, dry_run: bool):
    if dry_run:
        return None
    try:
        import ollama
    except ImportError:
        log.error("python package 'ollama' not installed (pip install ollama); running as dry run")
        return None
    try:
        details = ollama.show(model)
        log.info(f"model {model}: digest={str(details.get('digest') or details.get('modified_at'))[:24]} "
                 f"details={details.get('details')}")
    except Exception as exc:
        log.error(f"Ollama not reachable or model {model!r} not pulled ({exc}); running as dry run")
        return None
    return ollama


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", type=Path, default=Path("output/extracted.json"))
    ap.add_argument("--prepared", type=Path, default=Path("prepared"))
    ap.add_argument("--output", type=Path, default=Path("output"))
    ap.add_argument("--logs", type=Path, default=Path("logs"))
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--force", action="store_true", help="ask the LLM for every record (evaluation)")
    ap.add_argument("--dry-run", action="store_true", help="build and log prompts, do not call the LLM")
    ap.add_argument("--run-id", default=datetime.now().strftime("%Y%m%dT%H%M%S"))
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    log_path = setup_logging(args.logs, args.run_id, args.verbose)
    log.info(f"run_id={args.run_id} step={STEP} model={args.model} options={OPTIONS} "
             f"force={args.force} dry_run={args.dry_run}")

    records = json.loads(args.input.read_text(encoding="utf-8"))
    pending = [r["source_file"] for r in records if needs_llm(r, args.force)]
    log.info(f"{len(pending)} of {len(records)} record(s) need the LLM: {pending}")
    client = get_client(args.model, args.dry_run) if pending else None

    final = []
    for r in records:
        try:
            final.append(process(r, args.prepared, client, args.model, args.force, args.dry_run or client is None))
        except Exception:
            log.exception(f"[{r.get('source_file')}] LLM fallback failed; record kept unchanged")
            final.append(r)

    write_outputs(final, args.output, "final")
    counts = Counter(r["status"] for r in final)
    log.info(f"written {args.output / 'final.json'} and .csv")
    log.info(f"finished: {dict(counts)}, LLM called for "
             f"{sum(bool(r.get('llm', {}).get('called')) for r in final)} record(s). Log: {log_path}")
    return 1 if counts.get("failed") else 0


if __name__ == "__main__":
    sys.exit(main())
