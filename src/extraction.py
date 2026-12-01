"""Component 2 - rule-based extraction: notebook sections 7-11, logged like the notebook cell outputs.

Run on its own (with PDF preparation) to see the log:   python src/extraction.py
"""
import logging, re
from collections import Counter
from datetime import date
from pprint import pformat

import pandas as pd

from pdf_preparation import short, table

log = logging.getLogger("extraction")

# ---- configuration: add a language by extending the lists ----------------------------
TRADE_NAME_LABELS = ["Handelsnaam", "Trade name", "Product name", "Productnaam", "Handelsname"]
REVISION_LABELS = ["herzien op", "Datum herziening", "Revisiedatum", "Revision date", "Date of revision"]
NOT_APPLICABLE = r"(Gevarenaanduidingen|Hazard statements)[^\n]*(Niet van toepassing|Not applicable)"
SECTIONS = {"1.1": (r"^[\W\s]*1\.1\.?\s", r"^[\W\s]*1\.2\.?\s"),
            "2.2": (r"^[\W\s]*2\.2\.?\s", r"^[\W\s]*2\.3\.?\s|^[\W\s]*(RUBRIEK|SECTION)\s*3\b")}
HAZARD_CODE = re.compile(r"\b(EUH\d{3}|H\d{3}[A-Za-z]{0,2})\b")
DATE = r"(\d{1,2}[./-]\d{1,2}[./-]\d{4})"
# ---------------------------------------------------------------------------------------


def get_section(text, name):
    start, end = SECTIONS[name]
    s = re.search(start, text, re.M | re.I)
    if not s:
        return None
    e = re.search(end, text[s.end():], re.M | re.I)
    return text[s.start(): s.end() + e.start() if e else len(text)]


def trade_names(text):
    """Every `Label: value` and two-column `Label\\n: value` occurrence (with repeats); UFI stripped."""
    pat = rf"(?:^|·)\s*(?:{'|'.join(TRADE_NAME_LABELS)})\s*\n?\s*:\s*([^\n]+)"
    names = [re.split(r"\s+UFI\s*:", m.strip(), flags=re.I)[0] for m in re.findall(pat, text, re.I | re.M)]
    return [" ".join(n.split()) for n in names if n.strip()]


def parse_date(s):
    try:
        d, m, y = map(int, re.split(r"[./-]", s))   # EU documents: day first
        return date(y, m, d)
    except ValueError:
        return None


def revision_dates(text):
    alt = "|".join(REVISION_LABELS)
    hits = re.findall(rf"(?:{alt})\s*:?\s*{DATE}", text, re.I) + re.findall(rf"{DATE}\s*\(\s*(?:{alt})\s*\)", text, re.I)
    return Counter(d for d in map(parse_date, hits) if d)


def extract_record(prepared):
    """The three fields, status and warnings for one prepared PDF (no logging)."""
    text, warnings = prepared["text"], []

    in_11 = list(dict.fromkeys(trade_names(get_section(text, "1.1") or "")))
    candidates = list(dict.fromkeys(in_11 + trade_names(text)))
    trade_name = in_11[0] if in_11 else None
    if len(candidates) > 1:
        warnings.append(f"trade name candidates disagree: {candidates}")
    overlay = next((o["overlay"] for o in prepared["overlays"] if trade_name and trade_name in o["covered"]), None)
    if overlay:
        warnings.append(f"trade name is covered by distributor overlay {overlay!r}; returned the manufacturer name")

    dates = revision_dates(text)
    revision = dates.most_common(1)[0][0].strftime("%d/%m/%Y") if dates else None
    if len(dates) > 1:
        warnings.append(f"conflicting revision dates: {sorted(map(str, dates))}")

    sec = get_section(text, "2.2") or ""
    codes = list(dict.fromkeys(HAZARD_CODE.findall(sec)))
    if codes and re.search(NOT_APPLICABLE, sec, re.I):
        warnings.append(f"hazard statements 'not applicable' but supplementary codes {codes} present; included")

    status = "failed" if not (trade_name and revision) else "needs_review" if warnings else "ok"
    return {"source_file": prepared["source_file"], "trade_name": trade_name, "trade_name_visible_overlay": overlay,
            "revision_date": revision, "hazard_statements": ", ".join(codes), "status": status,
            "warnings": warnings, "trade_name_candidates": candidates}


def extract_all(prepared):
    """Runs notebook steps 7-11 on all prepared PDFs and logs each step's output. Returns the records."""
    texts = {n: p["text"] for n, p in prepared.items()}

    out = []
    for n, t in texts.items():
        out += [f"===== {n}  section 1.1", get_section(t, "1.1") or "<not found>"]
    log.info("## 7. Section segmentation - section 1.1\n" + "\n".join(out))
    out = []
    for n, t in texts.items():
        s = get_section(t, "2.2") or ""
        out += [f"===== {n}  section 2.2  ({len(s)} chars)", s[:1400], "..."]
    log.info("## 7. Section segmentation - section 2.2\n" + "\n".join(out))

    rows = [{"file": short(n), "date": m.group(1), "context": t[max(0, m.start() - 45): m.end() + 30].replace("\n", " | ")}
            for n, t in texts.items() for m in re.finditer(DATE, t)]
    dates = pd.DataFrame(rows).drop_duplicates(["file", "date", "context"])
    log.info("## 8. Revision date: every date with its context\n"
             + table(dates.groupby(["file", "date"]).context.first().to_frame()))
    result = {short(n): ((c.most_common(1)[0][0].strftime("%d/%m/%Y") if c else None), dict(c))
              for n, t in texts.items() for c in [revision_dates(t)]}
    log.info("## 8. Revision date: chosen value and counts\n" + pformat(result))

    rows = []
    for n, t in texts.items():
        everywhere = list(dict.fromkeys(HAZARD_CODE.findall(t)))
        in_22 = list(dict.fromkeys(HAZARD_CODE.findall(get_section(t, "2.2") or "")))
        rows.append({"file": short(n), "anywhere": ", ".join(everywhere), "section 2.2": ", ".join(in_22),
                     "only outside 2.2": ", ".join(c for c in everywhere if c not in in_22)})
    log.info("## 9. Hazard statements: why scope to 2.2?\n" + table(pd.DataFrame(rows)))

    records = [extract_record(p) for p in prepared.values()]

    rows = [{"file": short(r["source_file"]), "in 1.1": trade_names(get_section(texts[r["source_file"]], "1.1") or ""),
             "all occurrences": dict(Counter(trade_names(texts[r["source_file"]]))),
             "visible overlay": r["trade_name_visible_overlay"]} for r in records]
    log.info("## 10. Trade name candidates\n" + table(pd.DataFrame(rows)))

    summary = pd.DataFrame([{"file": short(r["source_file"]), "trade_name": r["trade_name"], "revision_date": r["revision_date"],
                             "hazard_statements": r["hazard_statements"], "status": r["status"]} for r in records])
    log.info("## 11. Summary\n" + table(summary))
    for r in records:
        for w in r["warnings"]:
            log.warning(f"[{r['source_file']}] {w}")
    return records


if __name__ == "__main__":
    from pdf_preparation import DATA, prepare_all, setup_logging
    setup_logging("extraction.py")
    logging.getLogger("pdf_preparation").setLevel(logging.WARNING)   # show only this component
    extract_all(prepare_all(sorted(DATA.glob("*.pdf"))))
