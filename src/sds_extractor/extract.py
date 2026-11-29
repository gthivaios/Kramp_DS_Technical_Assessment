"""Rule-based extraction: section segmentation + per-field extractors.

Every extractor returns (value, evidence, warnings) so the pipeline can log
exactly where a value came from.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "labels.yaml"

HAZARD_CODE_RE = re.compile(r"\b(EUH\d{3}|H\d{3}[A-Za-z]{0,2})\b")
# dd.mm.yyyy, d-m-yyyy, dd/mm/yyyy and ISO yyyy-mm-dd
DATE_RE = r"(\d{1,2}[./-]\d{1,2}[./-]\d{4}|\d{4}-\d{2}-\d{2})"


@dataclass
class Config:
    trade_name_labels: list[str]
    revision_date_labels: list[str]
    excluded_date_labels: list[str]
    section_1_1: str
    section_1_2: str
    section_2_2: str
    section_2_3: str
    not_applicable: list[str]

    @classmethod
    def load(cls, path: Path = CONFIG_PATH) -> "Config":
        return cls(**yaml.safe_load(path.read_text(encoding="utf-8")))


@dataclass
class Extracted:
    value: object = None
    evidence: str | None = None
    warnings: list[str] = field(default_factory=list)
    candidates: list[str] = field(default_factory=list)


def _alt(labels: list[str]) -> str:
    return "|".join(labels)


# --------------------------------------------------------------------- sections
def get_section(text: str, start_pat: str, end_pat: str) -> str | None:
    """Text from the first line matching start_pat up to the next end_pat line.
    Works across page breaks because it operates on the concatenated text."""
    start = re.search(start_pat, text, re.M | re.I)
    if not start:
        return None
    end = re.search(end_pat, text[start.end():], re.M | re.I)
    stop = start.end() + end.start() if end else len(text)
    return text[start.start():stop]


# ------------------------------------------------------------------- trade name
def _clean_name(raw: str) -> str:
    name = raw.strip().lstrip("·:•- ").strip()
    name = re.split(r"\s+UFI\s*:", name, flags=re.I)[0]  # never include UFI
    return re.sub(r"\s+", " ", name).strip()


def _label_values(text: str, labels: list[str]) -> list[tuple[str, str]]:
    """Find `Label: value` and `Label\\n: value` (two-column layouts)."""
    pat = re.compile(
        rf"(?:^|·)\s*(?:{_alt(labels)})\s*\n?\s*:\s*(?P<v>[^\n]+)", re.I | re.M
    )
    return [(_clean_name(m.group("v")), m.group(0).strip()) for m in pat.finditer(text)]


def extract_trade_name(full: str, cfg: Config) -> Extracted:
    out = Extracted()
    sec = get_section(full, cfg.section_1_1, cfg.section_1_2)
    if sec is None:
        out.warnings.append("section 1.1 not found")
        sec = full  # fall back to whole document, flagged
    hits = [h for h in _label_values(sec, cfg.trade_name_labels) if h[0]]
    if not hits:
        out.warnings.append("trade name label not found in section 1.1")
        return out
    out.value, out.evidence = hits[0]

    # Cross-check: many SDSs repeat the trade name in each page header.
    others = [v for v, _ in _label_values(full, cfg.trade_name_labels) if v]
    out.candidates = list(dict.fromkeys([out.value, *others]))
    if len(out.candidates) > 1:
        out.warnings.append(f"trade name candidates disagree: {out.candidates}")
    return out


# ---------------------------------------------------------------- revision date
def _parse_date(s: str) -> date | None:
    s = s.strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            y, m, d = map(int, s.split("-"))
        else:
            d, m, y = map(int, re.split(r"[./-]", s))  # EU SDS: day first
        return date(y, m, d)
    except ValueError:
        return None


def _dates_for(full: str, labels: list[str]) -> list[tuple[date, str]]:
    alt = _alt(labels)
    pats = [
        rf"(?:{alt})\s*:?\s*{DATE_RE}",          # Label: 15.07.2026
        rf"{DATE_RE}\s*\(\s*(?:{alt})\s*\)",     # 21-7-2026 (Datum herziening)
    ]
    found = []
    for p in pats:
        for m in re.finditer(p, full, re.I):
            d = _parse_date(m.group(1))
            if d:
                found.append((d, m.group(0)))
    return found


def extract_revision_date(full: str, cfg: Config) -> Extracted:
    out = Extracted()
    hits = _dates_for(full, cfg.revision_date_labels)
    if not hits:
        out.warnings.append("no revision date label found")
        return out
    counts = Counter(d for d, _ in hits)
    best, _ = counts.most_common(1)[0]
    if len(counts) > 1:
        out.warnings.append(
            f"conflicting revision dates {sorted(x.isoformat() for x in counts)}; "
            f"chose most frequent"
        )
    out.value = best.strftime("%d/%m/%Y")
    out.evidence = next(e for d, e in hits if d == best)

    # Sanity check against print/issue dates (logged, not used as value).
    excluded = _dates_for(full, cfg.excluded_date_labels)
    out.candidates = sorted({e for _, e in excluded})
    if best > date.today():
        out.warnings.append("revision date is in the future")
    return out


# ------------------------------------------------------------ hazard statements
def extract_hazard_statements(full: str, cfg: Config) -> Extracted:
    out = Extracted(value=[])
    sec = get_section(full, cfg.section_2_2, cfg.section_2_3)
    if sec is None:
        out.warnings.append("section 2.2 not found")
        return out
    out.evidence = sec[:300]
    codes = list(dict.fromkeys(HAZARD_CODE_RE.findall(sec)))  # dedupe, keep order
    out.value = codes

    na = re.search(
        rf"(Gevarenaanduidingen|Hazard statements|Gefahrenhinweise)[^\n]*?({_alt(cfg.not_applicable)})",
        sec,
        re.I,
    )
    if na and codes:
        out.warnings.append(
            "hazard statements marked 'not applicable' but supplementary codes "
            f"present ({', '.join(codes)}); included them"
        )
    if not codes and not na:
        out.warnings.append("no hazard codes in section 2.2 and no 'not applicable' marker")
    return out
