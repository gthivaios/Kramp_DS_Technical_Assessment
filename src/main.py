"""Runs the whole pipeline with one command:   python src/main.py

PDF preparation -> rule-based extraction -> LLM fallback (only if needed), per PDF in data/.
Log:    logs/pipeline_<timestamp>.log   (one section per component, per file)
Result: output/results.json and output/results.csv
"""
import csv, json, logging
from datetime import datetime

from pdf_preparation import DATA, LOGS, ROOT, prepare_pdf
from extraction import extract_record
from llm_fallback import get_client, needs_llm, resolve_trade_name

OUTPUT = ROOT / "output"
log = logging.getLogger("pipeline")


def main():
    LOGS.mkdir(exist_ok=True)
    OUTPUT.mkdir(exist_ok=True)
    log_file = LOGS / f"pipeline_{datetime.now():%Y%m%dT%H%M%S}.log"
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(name)-15s | %(levelname)-7s | %(message)s",
                        handlers=[logging.FileHandler(log_file, encoding="utf-8"), logging.StreamHandler()])

    pdfs = sorted(DATA.glob("*.pdf"))
    log.info(f"{len(pdfs)} PDF(s) in {DATA}")
    prepared, records = {}, []

    for pdf in pdfs:
        log.info(f"========== {pdf.name}")
        try:
            prepared[pdf.name] = prepare_pdf(pdf)                                         # component 1
            records.append(extract_record(prepared[pdf.name]))                            # component 2
        except Exception:
            log.exception(f"[{pdf.name}] failed")
            records.append({"source_file": pdf.name, "trade_name": None, "revision_date": None,
                            "hazard_statements": "", "status": "failed", "warnings": ["exception, see log"]})

    log.info("========== LLM fallback")
    client = get_client() if any(r["source_file"] in prepared and needs_llm(r) for r in records) else None
    for r in records:
        if r["source_file"] in prepared:
            resolve_trade_name(r, prepared[r["source_file"]]["text"], client)             # component 3

    (OUTPUT / "results.json").write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
    with open(OUTPUT / "results.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, ["source_file", "trade_name", "trade_name_visible_overlay", "revision_date",
                               "hazard_statements", "status", "warnings"], extrasaction="ignore")
        w.writeheader()
        w.writerows({**r, "warnings": " | ".join(r["warnings"])} for r in records)

    log.info("========== summary")
    for r in records:
        log.info(f"{r['source_file']}: {r['trade_name']!r} | {r['revision_date']} | {r['hazard_statements']} | {r['status']}")
    log.info(f"results: {OUTPUT / 'results.json'}, log: {log_file}")


if __name__ == "__main__":
    main()
