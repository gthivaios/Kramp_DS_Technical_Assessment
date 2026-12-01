"""Runs the whole pipeline with one command:   python src/main.py

Component 1  PDF preparation   (notebook steps 1-6)
Component 2  extraction        (notebook steps 7-11)
Component 3  LLM validation    (notebook step 12: LLM extracts the same fields, compared with the rules)

Log:    logs/pipeline.log (shared by all scripts; each run appended under a RUN header)
Result: output/results.json and output/results.csv
"""
import csv, json, logging

from pdf_preparation import DATA, ROOT, prepare_all, setup_logging
from extraction import extract_all
from llm_validation import validate_all

OUTPUT = ROOT / "output"
log = logging.getLogger("pipeline")


def main():
    log_file = setup_logging("main.py")
    pdfs = sorted(DATA.glob("*.pdf"))
    log.info(f"{len(pdfs)} PDF(s) in {DATA}")

    log.info("########## Component 1 - PDF preparation")
    prepared = prepare_all(pdfs)

    log.info("########## Component 2 - extraction")
    records = extract_all(prepared)

    log.info("########## Component 3 - LLM validation")
    validate_all(records, prepared)

    OUTPUT.mkdir(exist_ok=True)
    (OUTPUT / "results.json").write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
    with open(OUTPUT / "results.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, ["source_file", "trade_name", "trade_name_visible_overlay", "revision_date",
                               "hazard_statements", "status", "llm_validation", "warnings"], extrasaction="ignore")
        w.writeheader()
        w.writerows({**r, "warnings": " | ".join(r["warnings"])} for r in records)
    log.info(f"results: {OUTPUT / 'results.json'}, log: {log_file}")


if __name__ == "__main__":
    main()
