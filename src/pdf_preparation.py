"""Component 1 - PDF preparation (notebook sections 1-6, without rendering).

Run on its own to see the log:   python src/pdf_preparation.py
"""
import logging, re
from datetime import datetime
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
DATA, LOGS = ROOT / "data", ROOT / "logs"
WHITE = (1.0, 1.0, 1.0)
log = logging.getLogger("pdf_preparation")


def centre(bbox):
    r = pymupdf.Rect(bbox)
    return pymupdf.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)


def snippet(text, n=300):
    i = text.find("1.1")
    return text[i:i + n] if i >= 0 else "<1.1 not found>"


def find_overlays(page):
    """A white mask that hides earlier text and has later text on top."""
    masks = [(d["seqno"], d["rect"]) for d in page.get_drawings()
             if d.get("fill") and tuple(round(c, 2) for c in d["fill"][:3]) == WHITE
             and d["rect"].get_area() < 0.3 * page.rect.get_area()]
    overlays = []
    for seq, rect in masks:
        texts = [(t["seqno"], "".join(chr(c[0]) for c in t["chars"]).strip())
                 for t in page.get_texttrace() if rect.contains(centre(t["bbox"]))]
        under = [t for s, t in texts if s < seq and t]
        over = [t for s, t in texts if s > seq and t]
        if under and over:
            overlays.append({"page": page.number + 1, "bbox": list(rect),
                             "covered_text": " ".join(under), "overlay_text": " ".join(over)})
    return overlays


def clean_text(page, overlays):
    """Drop overlay text and invisible white text (keep white text on coloured bars)."""
    fills = [d["rect"] for d in page.get_drawings() if d.get("fill") and min(d["fill"][:3]) < 0.95]
    lines, dropped = [], []
    for block in page.get_text("dict", sort=False)["blocks"]:
        for line in block.get("lines", []):
            parts = []
            for s in line["spans"]:
                c, t = centre(s["bbox"]), s["text"].strip()
                if any(t and t in o["overlay_text"] and pymupdf.Rect(o["bbox"]).contains(c) for o in overlays):
                    continue
                if s["color"] == 0xFFFFFF and not any(f.contains(c) for f in fills):
                    dropped.append(t)
                    continue
                parts.append(s["text"])
            if "".join(parts).strip():
                lines.append("".join(parts).rstrip())
    return "\n".join(lines), dropped


def prepare_pdf(path):
    """Returns {source_file, text, overlays} - the clean text of all pages and the overlays found."""
    doc = pymupdf.open(path)
    name, p1 = path.name, doc[0]

    chars = sum(len(p.get_text()) for p in doc)
    log.info(f"[{name}] inventory: {doc.page_count} pages, {chars} chars, "
             f"producer={doc.metadata.get('producer')!r}, creator={doc.metadata.get('creator')!r}")

    log.info(f"[{name}] naive text (stream order):\n{snippet(p1.get_text())}")
    log.info(f"[{name}] naive text (sort=True):\n{snippet(p1.get_text(sort=True))}")

    for b in p1.get_text("dict", sort=False)["blocks"]:
        for l in b.get("lines", []):
            for s in l["spans"]:
                if s["bbox"][1] < 260 and s["text"].strip():
                    log.info(f"[{name}] span y={s['bbox'][1]:.0f} {s['font']} #{s['color']:06x} {s['text']!r}")

    texts, overlays = [], []
    for page in doc:
        page_overlays = find_overlays(page)
        text, dropped = clean_text(page, page_overlays)
        texts.append(text)
        overlays += page_overlays
        for d in dropped:
            log.info(f"[{name}] page {page.number + 1}: dropped invisible text {d!r}")
    for over, covered in {(re.sub(r"\s*\d+/\d+$", "", o["overlay_text"]), o["covered_text"]) for o in overlays}:
        log.info(f"[{name}] overlay: {over!r} covers {covered!r}")

    text = "\n".join(texts)
    log.info(f"[{name}] clean text, section 1.1:\n{snippet(text)}")
    return {"source_file": name, "text": text, "overlays": overlays}


if __name__ == "__main__":
    LOGS.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(name)s | %(levelname)s | %(message)s",
                        handlers=[logging.FileHandler(LOGS / f"pdf_preparation_{datetime.now():%Y%m%dT%H%M%S}.log",
                                                      encoding="utf-8"), logging.StreamHandler()])
    for pdf in sorted(DATA.glob("*.pdf")):
        prepare_pdf(pdf)
