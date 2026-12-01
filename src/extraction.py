"""Component 2 - rule-based extraction of trade name, revision date and hazard statements.

Run on its own (with PDF preparation) to see the log:   python src/extraction.py
"""
import logging, re
from collections import Counter
from datetime import date, datetime

log = logging.getLogger("extraction")

# ---- configuration: add a language by extending the lists ----------------------------
TRADE_NAME_LABELS = ["Handelsnaam", "Trade name", "Product name", "Productnaam", "Handelsname"]
REVISION_LABELS = ["herzien op", "Datum herziening", "Revisiedatum", "Revision date", "Date of revision"]
OTHER_DATE_LABELS = ["Afdrukdatum", "Datum van uitgave", "Vervangt versie van", "Printing date", "Supersedes"]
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
    """All `Label: value` and two-column `Label\\n: value` occurrences; UFI stripped."""
    pat = rf"(?:^|·)\s*(?:{'|'.join(TRADE_NAME_LABELS)})\s*\n?\s*:\s*([^\n]+)"
    names = [re.split(r"\s+UFI\s*:", m.strip(), flags=re.I)[0] for m in re.findall(pat, text, re.I | re.M)]
    return list(dict.fromkeys(" ".join(n.split()) for n in names if n.strip()))


def parse_date(s):
    try:
        d, m, y = map(int, re.split(r"[./-]", s))   # EU documents: day first
        return date(y, m, d)
    except ValueError:
        return None


def find_dates(text, labels):
    alt = "|".join(labels)
    hits = re.findall(rf"(?:{alt})\s*:?\s*{DATE}", text, re.I) + re.findall(rf"{DATE}\s*\(\s*(?:{alt})\s*\)", text, re.I)
    return [d for d in map(parse_date, hits) if d]


def extract_record(prepared):
    name, text, warnings = prepared["source_file"], prepared["text"], []

    # trade name: first value in section 1.1, cross-checked with the page headers
    in_11 = trade_names(get_section(text, "1.1") or "")
    candidates = list(dict.fromkeys(in_11 + trade_names(text)))
    trade_name = in_11[0] if in_11 else None
    if len(candidates) > 1:
        warnings.append(f"trade name candidates disagree: {candidates}")
    overlay = next((o["overlay_text"] for o in prepared["overlays"]
                    if trade_name and trade_name in o["covered_text"]), None)
    if overlay:
        warnings.append(f"trade name is covered by distributor overlay {overlay!r}; returned the manufacturer name")
    log.info(f"[{name}] trade_name = {trade_name!r}  (candidates {candidates}, visible overlay {overlay!r})")

    # revision date: revision labels only, most frequent value
    dates = Counter(find_dates(text, REVISION_LABELS))
    revision = dates.most_common(1)[0][0].strftime("%d/%m/%Y") if dates else None
    if len(dates) > 1:
        warnings.append(f"conflicting revision dates: {sorted(map(str, dates))}")
    log.info(f"[{name}] revision_date = {revision!r}  (seen {sum(dates.values())}x; "
             f"other dates ignored: {sorted({d.strftime('%d/%m/%Y') for d in find_dates(text, OTHER_DATE_LABELS)})})")

    # hazard statements: H/EUH codes in section 2.2 only
    sec = get_section(text, "2.2") or ""
    codes = list(dict.fromkeys(HAZARD_CODE.findall(sec)))
    if codes and re.search(NOT_APPLICABLE, sec, re.I):
        warnings.append(f"hazard statements 'not applicable' but supplementary codes {codes} present; included")
    ignored = [c for c in dict.fromkeys(HAZARD_CODE.findall(text)) if c not in codes]
    log.info(f"[{name}] hazard_statements = {codes}  (codes outside 2.2 ignored: {ignored})")

    for w in warnings:
        log.warning(f"[{name}] {w}")
    status = "failed" if not (trade_name and revision) else "needs_review" if warnings else "ok"
    log.info(f"[{name}] status = {status}")
    return {"source_file": name, "trade_name": trade_name, "trade_name_visible_overlay": overlay,
            "revision_date": revision, "hazard_statements": ", ".join(codes), "status": status,
            "warnings": warnings, "trade_name_candidates": candidates}


if __name__ == "__main__":
    from pdf_preparation import DATA, LOGS, prepare_pdf
    LOGS.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(name)s | %(levelname)s | %(message)s",
                        handlers=[logging.FileHandler(LOGS / f"extraction_{datetime.now():%Y%m%dT%H%M%S}.log",
                                                      encoding="utf-8"), logging.StreamHandler()])
    logging.getLogger("pdf_preparation").setLevel(logging.WARNING)   # show only this component
    for pdf in sorted(DATA.glob("*.pdf")):
        extract_record(prepare_pdf(pdf))
