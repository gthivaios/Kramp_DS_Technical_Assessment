"""
Component 1 - PDF preparation.

Reads every SDS PDF in an input folder and writes one JSON file per PDF with
clean text per page, ready for the extraction step.

What "clean" means (findings from notebooks/01_explore_sds.ipynb):
  * Text is read in content-stream order, so label/value pairs stay together.
  * Overlays are removed: text drawn AFTER a small white rectangle that hides
    EARLIER text (the distributor writes its article description over the
    manufacturer's trade name). Overlays are kept in the JSON as metadata.
  * Invisible text is removed: white text with nothing coloured behind it.
    White text on a coloured bar (section headings) is visible and kept.

Usage:
    python src/pdf_preparation.py --input data --output prepared --logs logs
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sys
from datetime import datetime
from pathlib import Path

import pymupdf

STEP = "pdf_preparation"
WHITE_RGB = (1.0, 1.0, 1.0)
WHITE_INT = 0xFFFFFF
MAX_MASK_AREA = 0.3          # white rectangles larger than 30% of the page are backgrounds
MIN_CHARS_PER_PAGE = 100     # below this the PDF is probably scanned

log = logging.getLogger(STEP)


# ----------------------------------------------------------------------------- logging
def setup_logging(log_dir: Path, run_id: str, verbose: bool) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"{STEP}_{run_id}.log"
    fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s")
    fh = logging.FileHandler(path, encoding="utf-8")
    fh.setFormatter(fmt)
    fh.setLevel(logging.DEBUG)                 # the file gets everything
    ch = logging.StreamHandler(sys.stderr)
    ch.setFormatter(fmt)
    ch.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.setLevel(logging.DEBUG)
    log.handlers[:] = [fh, ch]
    return path


# ------------------------------------------------------------------------ geometry
def _centre(r: pymupdf.Rect) -> pymupdf.Point:
    return pymupdf.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)


def analyse_drawings(page: pymupdf.Page):
    """Return (coloured fill rectangles, [(seqno, rect)] of small white masks)."""
    coloured, masks = [], []
    page_area = page.rect.width * page.rect.height
    for d in page.get_drawings():
        fill = d.get("fill")
        if not fill:
            continue
        r = d["rect"]
        if tuple(round(c, 2) for c in fill[:3]) == WHITE_RGB:
            if 0 < r.get_area() < MAX_MASK_AREA * page_area:
                masks.append((d["seqno"], r))
        else:
            coloured.append(r)
    return coloured, masks


def find_overlays(page: pymupdf.Page, masks) -> list[dict]:
    """A mask is an overlay only if it hides earlier text AND has later text on top.
    (A white table cell with text on it is normal layout.)"""
    if not masks:
        return []
    traces = page.get_texttrace()          # text with drawing order (seqno)
    overlays = []
    for m_seq, m_rect in masks:
        under, over = [], []
        for t in traces:
            if not m_rect.contains(_centre(pymupdf.Rect(t["bbox"]))):
                continue
            text = "".join(chr(c[0]) for c in t["chars"]).strip()
            if text:
                (under if t["seqno"] < m_seq else over).append(text)
        if under and over:
            overlays.append({
                "page": page.number + 1,
                "bbox": [round(v, 1) for v in m_rect],
                "covered_text": " ".join(under),
                "overlay_text": " ".join(over),
            })
    return overlays


def _in_overlay(span: dict, overlays: list[dict]) -> bool:
    c = _centre(pymupdf.Rect(span["bbox"]))
    t = span["text"].strip()
    return any(
        t and t in o["overlay_text"] and pymupdf.Rect(o["bbox"]).contains(c) for o in overlays
    )


def _is_invisible(span: dict, coloured: list[pymupdf.Rect]) -> bool:
    if span.get("alpha", 255) == 0:
        return True
    if span.get("color") != WHITE_INT:
        return False
    c = _centre(pymupdf.Rect(span["bbox"]))
    return not any(r.contains(c) for r in coloured)


# ---------------------------------------------------------------------- main logic
def prepare_page(page: pymupdf.Page) -> dict:
    coloured, masks = analyse_drawings(page)
    overlays = find_overlays(page, masks)
    lines, dropped = [], []
    for block in page.get_text("dict", sort=False)["blocks"]:
        for line in block.get("lines", []):
            parts = []
            for span in line["spans"]:
                if _in_overlay(span, overlays):
                    continue
                if _is_invisible(span, coloured):
                    if span["text"].strip():
                        dropped.append(span["text"].strip())
                    continue
                parts.append(span["text"])
            text = "".join(parts).rstrip()
            if text.strip():
                lines.append(text)
    return {
        "page": page.number + 1,
        "text": "\n".join(lines),
        "dropped_invisible": dropped,
        "overlays": overlays,
    }


def prepare_pdf(path: Path) -> dict:
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    with pymupdf.open(path) as doc:
        if doc.is_encrypted:
            raise ValueError("PDF is encrypted")
        meta = {k: doc.metadata.get(k) for k in ("producer", "creator", "creationDate", "modDate")}
        pages = [prepare_page(p) for p in doc]
    return {"source_file": path.name, "sha256": sha, "page_count": len(pages),
            "metadata": meta, "pages": pages}


def log_result(doc: dict) -> None:
    f = doc["source_file"]
    chars = sum(len(p["text"]) for p in doc["pages"])
    log.info(f"[{f}] pages={doc['page_count']} chars={chars} sha256={doc['sha256'][:12]} "
             f"producer={doc['metadata'].get('producer')!r} creator={doc['metadata'].get('creator')!r}")
    if chars < MIN_CHARS_PER_PAGE * doc["page_count"]:
        log.warning(f"[{f}] little text ({chars} chars) - scanned PDF? OCR is out of scope")

    for p in doc["pages"]:
        log.debug(f"[{f}] page {p['page']}: {len(p['text'])} chars")
        for d in p["dropped_invisible"]:
            log.info(f"[{f}] page {p['page']}: dropped invisible text {d!r}")

    # Overlays repeat on every page: log each, then a summary per distinct overlay
    distinct: dict[tuple, list[int]] = {}
    for p in doc["pages"]:
        for o in p["overlays"]:
            log.debug(f"[{f}] page {o['page']}: overlay {o['overlay_text']!r} covers {o['covered_text']!r}")
            # group per-page variants such as "www.bison.net 3/13" by dropping the page counter
            key = tuple(re.sub(r"\s*\d+/\d+$", "", t) for t in (o["covered_text"], o["overlay_text"]))
            distinct.setdefault(key, []).append(o["page"])
    for (covered, over), pages in distinct.items():
        log.info(f"[{f}] overlay on {len(pages)} page(s): {over!r} covers {covered!r}")
    if not distinct:
        log.info(f"[{f}] no overlays")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", type=Path, default=Path("data"))
    ap.add_argument("--output", type=Path, default=Path("prepared"))
    ap.add_argument("--logs", type=Path, default=Path("logs"))
    ap.add_argument("--run-id", default=datetime.now().strftime("%Y%m%dT%H%M%S"))
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    log_path = setup_logging(args.logs, args.run_id, args.verbose)
    log.info(f"run_id={args.run_id} step={STEP} pymupdf={pymupdf.__version__} "
             f"python={sys.version.split()[0]} input={args.input} output={args.output}")

    pdfs = sorted(args.input.glob("*.pdf"))
    if not pdfs:
        log.error(f"no PDFs found in {args.input}")
        return 1
    args.output.mkdir(parents=True, exist_ok=True)

    ok, failed = 0, 0
    for pdf in pdfs:
        try:
            doc = prepare_pdf(pdf)
            log_result(doc)
            out = args.output / f"{pdf.stem}.json"
            out.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
            log.info(f"[{pdf.name}] written {out}")
            ok += 1
        except Exception:
            log.exception(f"[{pdf.name}] preparation failed")
            failed += 1

    log.info(f"finished: {ok} prepared, {failed} failed. Log: {log_path}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
