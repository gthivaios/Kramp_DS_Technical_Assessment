"""
Component 1 - PDF preparation.

Script version of notebooks/01_explore_sds.ipynb, sections 1-6. Every step logs
what the notebook cell showed, so a run can be reviewed from the log file alone.

  Step 1  Inventory            pages, producer, text layer present or scanned?
  Step 2  Naive extraction     section 1.1 in content-stream order vs sort=True
  Step 3  Page rendering       PNG of the top of page 1 (what a human sees)
  Step 4  Text spans           font, size, colour, position of header spans
  Step 5  Drawing order        overlays: white mask hiding earlier text, new text on top
  Step 6  Clean text           overlay + invisible text removed -> prepared JSON

Output per PDF:
  prepared/<name>.json            clean text per page + overlays + metadata (input for extraction.py)
  prepared/previews/<name>_p1.png rendered top of page 1 (step 3)
  logs/pdf_preparation_<run>.log  everything above, step by step

Usage:
    python src/pdf_preparation.py --input data --output prepared --logs logs [--no-previews] [-v]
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
log = logging.getLogger(STEP)

# ----------------------------------------------------------------------- settings
WHITE_RGB = (1.0, 1.0, 1.0)
WHITE_INT = 0xFFFFFF
MAX_MASK_AREA = 0.3          # white rectangles larger than 30% of the page are page backgrounds
MIN_CHARS_PER_PAGE = 100     # below this the PDF is probably scanned (OCR out of scope)
HEADER_HEIGHT = 260          # points from the top of page 1 inspected in steps 3-4
SNIPPET_CHARS = 300          # characters of section 1.1 shown in step 2
PREVIEW_DPI = 90


# ------------------------------------------------------------------------ logging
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


def log_block(title: str, text: str) -> None:
    """Multi-line output (snippets, tables) logged as one indented block."""
    body = "\n".join(f"        {line}" for line in text.splitlines()) or "        <empty>"
    log.debug(f"{title}\n{body}")


# ------------------------------------------------------------------------ helpers
def _centre(r: pymupdf.Rect) -> pymupdf.Point:
    return pymupdf.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)


def _snippet(text: str, anchor: str = "1.1", n: int = SNIPPET_CHARS) -> str:
    i = text.find(anchor)
    return text[i:i + n] if i >= 0 else f"<{anchor!r} not found>"


# ============================================================ STEP 1 - inventory
def step1_inventory(path: Path, doc: pymupdf.Document) -> dict:
    chars = sum(len(pg.get_text()) for pg in doc)
    info = {
        "source_file": path.name,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "page_count": doc.page_count,
        "chars": chars,
        "chars_per_page": chars // max(doc.page_count, 1),
        "encrypted": doc.is_encrypted,
        "metadata": {k: doc.metadata.get(k) for k in ("producer", "creator", "creationDate", "modDate")},
    }
    log.info(f"  [1 inventory] pages={info['page_count']} chars={chars} "
             f"chars/page={info['chars_per_page']} encrypted={info['encrypted']} "
             f"sha256={info['sha256'][:12]}")
    log.info(f"  [1 inventory] producer={info['metadata']['producer']!r} "
             f"creator={info['metadata']['creator']!r}")
    if info["chars_per_page"] < MIN_CHARS_PER_PAGE:
        log.warning("  [1 inventory] little text - probably a scanned PDF; OCR is out of scope")
    else:
        log.info("  [1 inventory] text layer present - no OCR needed")
    return info


# ===================================================== STEP 2 - naive extraction
def step2_naive_extraction(doc: pymupdf.Document) -> dict:
    page = doc[0]
    default = _snippet(page.get_text())               # content-stream order
    sorted_ = _snippet(page.get_text(sort=True))      # reading order
    log_block("  [2 naive] section 1.1, content-stream order:", default)
    log_block("  [2 naive] section 1.1, sort=True:", sorted_)
    norm = lambda s: " ".join(s.split())
    differs = norm(default) != norm(sorted_)
    if differs:
        log.info("  [2 naive] the two reading orders differ -> text sharing a line may be "
                 "interleaved; inspect spans and drawing order")
    else:
        log.info("  [2 naive] both reading orders agree")
    return {"orders_differ": differs}


# ======================================================= STEP 3 - page rendering
def step3_render(doc: pymupdf.Document, stem: str, preview_dir: Path | None) -> str | None:
    if preview_dir is None:
        log.info("  [3 render] skipped (--no-previews)")
        return None
    preview_dir.mkdir(parents=True, exist_ok=True)
    page = doc[0]
    clip = pymupdf.Rect(0, 0, page.rect.width, HEADER_HEIGHT)
    out = preview_dir / f"{stem}_p1.png"
    page.get_pixmap(dpi=PREVIEW_DPI, clip=clip).save(out)
    log.info(f"  [3 render] top of page 1 saved to {out} (compare with the extracted text)")
    return str(out)


# ========================================================== STEP 4 - text spans
def step4_spans(doc: pymupdf.Document) -> list[dict]:
    rows = []
    for block in doc[0].get_text("dict", sort=False)["blocks"]:
        for line in block.get("lines", []):
            for s in line["spans"]:
                if s["bbox"][1] < HEADER_HEIGHT and s["text"].strip():
                    rows.append({"y": round(s["bbox"][1]), "x": round(s["bbox"][0]), "font": s["font"],
                                 "size": round(s["size"], 1), "color": f"#{s['color']:06x}",
                                 "text": s["text"].strip()})
    table = "\n".join(f"{r['y']:>4} {r['x']:>4}  {r['font']:<22} {r['size']:>5}  {r['color']}  {r['text']!r}"
                      for r in rows)
    log_block("  [4 spans] page 1 header spans (y, x, font, size, colour, text):",
              "   y    x  font                    size  colour   text\n" + table)

    fonts = sorted({r["font"] for r in rows})
    white = [r["text"] for r in rows if r["color"] == "#ffffff"]
    log.info(f"  [4 spans] {len(rows)} spans, fonts={fonts}")
    if white:
        log.info(f"  [4 spans] white spans (invisible, or on a coloured bar): {white}")
    return rows


# ======================================================== STEP 5 - drawing order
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
    """A white mask is an overlay only if it hides EARLIER text AND has LATER text on
    top. (A white table cell with text on it is normal layout, not an overlay.)"""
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
                (under if t["seqno"] < m_seq else over).append((t["seqno"], t["font"], text))
        if under and over:
            overlays.append({
                "page": page.number + 1,
                "mask_seqno": m_seq,
                "bbox": [round(v, 1) for v in m_rect],
                "covered_text": " ".join(t for _, _, t in under),
                "overlay_text": " ".join(t for _, _, t in over),
                "trace": [{"seqno": s, "font": f, "text": t, "position": "under"} for s, f, t in under]
                       + [{"seqno": s, "font": f, "text": t, "position": "over"} for s, f, t in over],
            })
    return overlays


def step5_overlays(doc: pymupdf.Document) -> dict[int, list[dict]]:
    per_page = {}
    for page in doc:
        _, masks = analyse_drawings(page)
        per_page[page.number] = find_overlays(page, masks)

    # Full drawing-order evidence for page 1 (as in the notebook)
    for o in per_page.get(0, []):
        lines = [f"white mask seqno={o['mask_seqno']} bbox={o['bbox']}"]
        lines += [f"{t['position'].upper():<6} seqno={t['seqno']:<5} {t['font']:<22} {t['text']!r}" for t in o["trace"]]
        log_block("  [5 overlays] page 1 drawing order:", "\n".join(lines))

    # Summary per distinct overlay; page counters like "3/13" are grouped
    distinct: dict[tuple, list[int]] = {}
    for overlays in per_page.values():
        for o in overlays:
            key = tuple(re.sub(r"\s*\d+/\d+$", "", t) for t in (o["covered_text"], o["overlay_text"]))
            distinct.setdefault(key, []).append(o["page"])
    for (covered, over), pages in distinct.items():
        log.info(f"  [5 overlays] on {len(pages)}/{doc.page_count} page(s): {over!r} covers {covered!r}")
    if not distinct:
        log.info("  [5 overlays] none")
    return per_page


# =========================================================== STEP 6 - clean text
def _in_overlay(span: dict, overlays: list[dict]) -> bool:
    c = _centre(pymupdf.Rect(span["bbox"]))
    t = span["text"].strip()
    return any(t and t in o["overlay_text"] and pymupdf.Rect(o["bbox"]).contains(c) for o in overlays)


def _is_invisible(span: dict, coloured: list[pymupdf.Rect]) -> bool:
    if span.get("alpha", 255) == 0:
        return True
    if span.get("color") != WHITE_INT:
        return False
    c = _centre(pymupdf.Rect(span["bbox"]))
    return not any(r.contains(c) for r in coloured)   # white on a coloured bar is visible


def clean_page(page: pymupdf.Page, overlays: list[dict]) -> dict:
    coloured, _ = analyse_drawings(page)
    lines, dropped = [], []
    # content-stream order keeps label/value pairs together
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
    return {"page": page.number + 1, "text": "\n".join(lines),
            "dropped_invisible": dropped, "overlays": overlays}


def step6_clean_text(doc: pymupdf.Document, overlays: dict[int, list[dict]]) -> list[dict]:
    pages = [clean_page(p, overlays[p.number]) for p in doc]
    for p in pages:
        log.debug(f"  [6 clean] page {p['page']}: {len(p['text'])} chars, "
                  f"{len(p['overlays'])} overlay(s), {len(p['dropped_invisible'])} invisible span(s) dropped")
        for d in p["dropped_invisible"]:
            log.info(f"  [6 clean] page {p['page']}: dropped invisible text {d!r}")
    log_block("  [6 clean] section 1.1 after cleaning:", _snippet(pages[0]["text"]))
    total = sum(len(p["text"]) for p in pages)
    log.info(f"  [6 clean] {total} chars of clean text over {len(pages)} page(s)")
    return pages


# ======================================================================= per PDF
def prepare_pdf(path: Path, preview_dir: Path | None = None) -> dict:
    """Run steps 1-6 on one PDF and return the prepared document."""
    with pymupdf.open(path) as doc:
        if doc.is_encrypted:
            raise ValueError("PDF is encrypted")
        info = step1_inventory(path, doc)
        naive = step2_naive_extraction(doc)
        preview = step3_render(doc, path.stem, preview_dir)
        step4_spans(doc)
        overlays = step5_overlays(doc)
        pages = step6_clean_text(doc, overlays)
    return {**info, "naive_orders_differ": naive["orders_differ"], "preview": preview, "pages": pages}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", type=Path, default=Path("data"))
    ap.add_argument("--output", type=Path, default=Path("prepared"))
    ap.add_argument("--logs", type=Path, default=Path("logs"))
    ap.add_argument("--no-previews", action="store_true", help="skip step 3 (page rendering)")
    ap.add_argument("--run-id", default=datetime.now().strftime("%Y%m%dT%H%M%S"))
    ap.add_argument("-v", "--verbose", action="store_true", help="also show DEBUG output on the console")
    args = ap.parse_args()

    log_path = setup_logging(args.logs, args.run_id, args.verbose)
    log.info(f"run_id={args.run_id} step={STEP} pymupdf={pymupdf.__version__} "
             f"python={sys.version.split()[0]} input={args.input} output={args.output}")

    pdfs = sorted(args.input.glob("*.pdf"))
    if not pdfs:
        log.error(f"no PDFs found in {args.input}")
        return 1
    args.output.mkdir(parents=True, exist_ok=True)
    preview_dir = None if args.no_previews else args.output / "previews"

    ok, failed = 0, 0
    for pdf in pdfs:
        log.info(f"===== {pdf.name}")
        try:
            prepared = prepare_pdf(pdf, preview_dir)
            out = args.output / f"{pdf.stem}.json"
            out.write_text(json.dumps(prepared, indent=2, ensure_ascii=False), encoding="utf-8")
            log.info(f"  written {out}")
            ok += 1
        except Exception:
            log.exception(f"  preparation failed for {pdf.name}")
            failed += 1

    log.info(f"finished: {ok} prepared, {failed} failed. Log: {log_path}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
