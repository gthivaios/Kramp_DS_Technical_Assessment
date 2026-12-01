"""
Component 2 - Rule-based extraction.

Reads the prepared JSON files (output of pdf_preparation.py) and extracts:
  * trade name         - section 1.1, label "Handelsnaam" / "Trade name" / ...
  * revision date      - revision labels only, normalised to dd/mm/yyyy
  * hazard statements  - H/EUH codes from section 2.2 only

Every record gets a status:
  ok            all fields found, no warnings
  needs_review  all fields found, but a warning was raised
  failed        trade name or revision date missing
and a list of trade-name candidates that the LLM fallback can choose from.

Usage:
    python src/extraction.py --input prepared --output output --logs logs
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import re
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path

STEP = "extraction"
log = logging.getLogger(STEP)

# =============================================================================
# CONFIGURATION - labels and patterns. Add a language by extending the lists.
# =============================================================================
TRADE_NAME_LABELS = ["Handelsnaam", "Trade name", "Product name", "Productnaam", "Handelsname"]

REVISION_DATE_LABELS = [
    "herzien op", "Datum herziening", "Herzieningsdatum", "Revisiedatum",
    "Revision date", "Date of revision", "Revised on", "Überarbeitet am",
]
# Similar-looking dates that must never be used as the revision date (logged only)
OTHER_DATE_LABELS = [
    "Afdrukdatum", "Printing date", "Datum van uitgave", "Date of issue",
    "Vervangt versie van", "Supersedes", "Datum van de vorige versie",
]
NOT_APPLICABLE = ["Niet van toepassing", "Not applicable", "Nicht anwendbar"]
HAZARD_LABELS = ["Gevarenaanduidingen", "Hazard statements", "Gefahrenhinweise"]

SECTIONS = {
    #       start of section             end of section
    "1.1": (r"^[\W\s]*1\.1\.?\s", r"^[\W\s]*1\.2\.?\s"),
    "2.2": (r"^[\W\s]*2\.2\.?\s", r"^[\W\s]*2\.3\.?\s|^[\W\s]*(RUBRIEK|SECTION|ABSCHNITT)\s*3\b"),
}

HAZARD_CODE = re.compile(r"\b(EUH\d{3}|H\d{3}[A-Za-z]{0,2})\b")      # H225, H361f, EUH066
DATE = r"(\d{1,2}[./-]\d{1,2}[./-]\d{4}|\d{4}-\d{2}-\d{2})"          # 15.07.2026, 21-7-2026, ISO
# =============================================================================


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


def _alt(labels: list[str]) -> str:
    return "|".join(re.escape(l) for l in labels)


def _short(s: str | None, n: int = 120) -> str:
    return " ".join((s or "").split())[:n]


# ------------------------------------------------------------------------- sections
def get_section(text: str, name: str) -> str | None:
    """Text from the section heading up to the next section heading.
    Works across page breaks because `text` is the whole document."""
    start_pat, end_pat = SECTIONS[name]
    start = re.search(start_pat, text, re.M | re.I)
    if not start:
        return None
    end = re.search(end_pat, text[start.end():], re.M | re.I)
    return text[start.start(): start.end() + end.start() if end else len(text)]


# ----------------------------------------------------------------------- trade name
def clean_name(raw: str) -> str:
    name = raw.strip().lstrip("·:•- ").strip()
    name = re.split(r"\s+UFI\s*:", name, flags=re.I)[0]      # never include UFI
    return re.sub(r"\s+", " ", name).strip()


def find_label_values(text: str) -> list[tuple[str, str]]:
    """`Label: value` and two-column `Label\\n: value`. Returns (value, evidence)."""
    pat = re.compile(rf"(?:^|·)\s*(?:{_alt(TRADE_NAME_LABELS)})\s*\n?\s*:\s*(?P<v>[^\n]+)", re.I | re.M)
    return [(clean_name(m["v"]), " ".join(m.group(0).split())) for m in pat.finditer(text)]


def extract_trade_name(text: str, overlays: list[dict]) -> dict:
    res = {"value": None, "evidence": None, "candidates": [], "visible_overlay": None, "warnings": []}
    sec = get_section(text, "1.1")
    if sec is None:
        res["warnings"].append("section 1.1 not found")
        return res

    hits = [h for h in find_label_values(sec) if h[0]]
    if not hits:
        res["warnings"].append("trade name label not found in section 1.1")
        return res
    res["value"], res["evidence"] = hits[0]

    # Cross-check with the name repeated in page headers
    everywhere = [v for v, _ in find_label_values(text) if v]
    res["candidates"] = list(dict.fromkeys([res["value"], *everywhere]))
    if len(res["candidates"]) > 1:
        res["warnings"].append(f"trade name candidates disagree: {res['candidates']}")

    # Was the name visually covered by a distributor overlay?
    covering = [o for o in overlays if res["value"] in o["covered_text"]]
    if covering:
        res["visible_overlay"] = covering[0]["overlay_text"]
        res["warnings"].append(
            f"trade name covered on {len({o['page'] for o in covering})} page(s) by "
            f"{res['visible_overlay']!r} (distributor article description); "
            f"returned the manufacturer name from the text layer"
        )
    return res


# -------------------------------------------------------------------- revision date
def parse_eu_date(s: str) -> date | None:
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            y, m, d = map(int, s.split("-"))
        else:
            d, m, y = map(int, re.split(r"[./-]", s))     # EU documents: day first
        return date(y, m, d)
    except ValueError:
        return None


def find_dates(text: str, labels: list[str]) -> list[tuple[date, str]]:
    alt = _alt(labels)
    patterns = [
        rf"(?:{alt})\s*:?\s*{DATE}",          # herzien op: 15.07.2026
        rf"{DATE}\s*\(\s*(?:{alt})\s*\)",     # 21-7-2026 (Datum herziening)
    ]
    out = []
    for p in patterns:
        for m in re.finditer(p, text, re.I):
            d = parse_eu_date(m.group(1))
            if d:
                out.append((d, " ".join(m.group(0).split())))
    return out


def extract_revision_date(text: str) -> dict:
    res = {"value": None, "evidence": None, "other_dates": [], "warnings": []}
    res["other_dates"] = sorted({e for _, e in find_dates(text, OTHER_DATE_LABELS)})
    hits = find_dates(text, REVISION_DATE_LABELS)
    if not hits:
        res["warnings"].append("no revision date label found")
        return res
    counts = Counter(d for d, _ in hits)
    best, n = counts.most_common(1)[0]
    if len(counts) > 1:
        res["warnings"].append(f"conflicting revision dates {sorted(d.isoformat() for d in counts)}; "
                               f"chose the most frequent")
    if best > date.today():
        res["warnings"].append("revision date is in the future")
    res["value"] = best.strftime("%d/%m/%Y")
    res["evidence"] = next(e for d, e in hits if d == best)
    res["occurrences"] = n
    return res


# ---------------------------------------------------------------- hazard statements
def extract_hazard_statements(text: str) -> dict:
    res = {"value": [], "evidence": None, "codes_outside_2_2": [], "warnings": []}
    sec = get_section(text, "2.2")
    if sec is None:
        res["warnings"].append("section 2.2 not found")
        return res
    codes = list(dict.fromkeys(HAZARD_CODE.findall(sec)))           # dedupe, keep order
    res["value"] = codes
    res["evidence"] = _short(sec, 200)
    res["codes_outside_2_2"] = [c for c in dict.fromkeys(HAZARD_CODE.findall(text)) if c not in codes]

    marked_na = re.search(rf"({_alt(HAZARD_LABELS)})[^\n]*?({_alt(NOT_APPLICABLE)})", sec, re.I)
    if marked_na and codes:
        res["warnings"].append(f"hazard statements marked 'not applicable' but supplementary codes "
                               f"present ({', '.join(codes)}); included them")
    if not codes and not marked_na:
        res["warnings"].append("no hazard codes in section 2.2 and no 'not applicable' marker")
    return res


# ------------------------------------------------------------------------ per file
def extract_record(prepared: dict) -> dict:
    f = prepared["source_file"]
    text = "\n".join(p["text"] for p in prepared["pages"])
    overlays = [o for p in prepared["pages"] for o in p["overlays"]]

    tn = extract_trade_name(text, overlays)
    rd = extract_revision_date(text)
    hz = extract_hazard_statements(text)

    # ---- log every output, with its evidence
    log.info(f"[{f}] trade_name = {tn['value']!r}   evidence: {tn['evidence']!r}")
    log.info(f"[{f}] trade_name candidates = {tn['candidates']}")
    if tn["visible_overlay"]:
        log.info(f"[{f}] trade_name visible overlay = {tn['visible_overlay']!r}")
    log.info(f"[{f}] revision_date = {rd['value']!r}   evidence: {rd['evidence']!r} "
             f"(seen {rd.get('occurrences', 0)}x)")
    for e in rd["other_dates"]:
        log.debug(f"[{f}] other date ignored: {e!r}")
    log.info(f"[{f}] hazard_statements = {', '.join(hz['value']) or '(none)'}")
    log.debug(f"[{f}] section 2.2 starts: {hz['evidence']!r}")
    if hz["codes_outside_2_2"]:
        log.debug(f"[{f}] codes outside 2.2 ignored (components/other sections): {hz['codes_outside_2_2']}")

    warnings = ([f"trade_name: {w}" for w in tn["warnings"]]
                + [f"revision_date: {w}" for w in rd["warnings"]]
                + [f"hazard_statements: {w}" for w in hz["warnings"]])
    for w in warnings:
        log.warning(f"[{f}] {w}")

    missing = [k for k, v in (("trade_name", tn["value"]), ("revision_date", rd["value"])) if not v]
    status = "failed" if missing else ("needs_review" if warnings else "ok")
    log.info(f"[{f}] status = {status}" + (f" (missing: {', '.join(missing)})" if missing else ""))

    return {
        "source_file": f,
        "sha256": prepared.get("sha256"),
        "trade_name": tn["value"],
        "trade_name_visible_overlay": tn["visible_overlay"],
        "revision_date": rd["value"],
        "hazard_statements": ", ".join(hz["value"]),
        "hazard_statement_list": hz["value"],
        "status": status,
        "warnings": warnings,
        "trade_name_candidates": tn["candidates"],
        "provenance": {
            "trade_name": {"method": "rule" if tn["value"] else "none", "evidence": tn["evidence"]},
            "revision_date": {"method": "rule" if rd["value"] else "none", "evidence": rd["evidence"]},
            "hazard_statements": {"method": "rule", "evidence": hz["evidence"]},
        },
    }


CSV_FIELDS = ["source_file", "trade_name", "trade_name_visible_overlay", "revision_date",
              "hazard_statements", "status", "warnings"]


def write_outputs(records: list[dict], out_dir: Path, stem: str) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{stem}.json").write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
    with open(out_dir / f"{stem}.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in records:
            w.writerow({**r, "warnings": " | ".join(r["warnings"])})


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", type=Path, default=Path("prepared"))
    ap.add_argument("--output", type=Path, default=Path("output"))
    ap.add_argument("--logs", type=Path, default=Path("logs"))
    ap.add_argument("--run-id", default=datetime.now().strftime("%Y%m%dT%H%M%S"))
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    log_path = setup_logging(args.logs, args.run_id, args.verbose)
    log.info(f"run_id={args.run_id} step={STEP} python={sys.version.split()[0]} "
             f"input={args.input} output={args.output}")

    files = sorted(args.input.glob("*.json"))
    if not files:
        log.error(f"no prepared JSON files in {args.input} - run pdf_preparation.py first")
        return 1

    records = []
    for fp in files:
        try:
            records.append(extract_record(json.loads(fp.read_text(encoding="utf-8"))))
        except Exception as exc:
            log.exception(f"[{fp.name}] extraction failed")
            records.append({"source_file": fp.name, "trade_name": None, "revision_date": None,
                            "hazard_statements": "", "status": "failed", "warnings": [f"exception: {exc}"]})

    write_outputs(records, args.output, "extracted")
    counts = Counter(r["status"] for r in records)
    log.info(f"written {args.output / 'extracted.json'} and .csv")
    log.info(f"finished: {dict(counts)}. Log: {log_path}")
    return 1 if counts.get("failed") else 0


if __name__ == "__main__":
    sys.exit(main())
