"""PDF -> clean text + detected overlays.

Finding from the sample SDSs: the distributor post-processes supplier SDSs.
On page 1 a white rectangle is drawn over the original trade name and the
distributor's article description (SKU, pack size, language) is written on top.
Page headers on later pages still carry the manufacturer's trade name.

Using drawing order (seqno) we separate:
  * normal text     -> main text
  * masked text     -> drawn BEFORE a white rectangle that covers it; kept in the
                       main text (original document content), reported as covered
  * overlay text    -> drawn AFTER a white mask, on top of it; removed from the
                       main text, reported separately
  * invisible text  -> white text with nothing coloured behind it; removed
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

log = logging.getLogger(__name__)

WHITE_RGB = (1.0, 1.0, 1.0)
WHITE_INT = 0xFFFFFF


@dataclass
class Overlay:
    page: int
    rect: pymupdf.Rect
    overlay_text: str
    covered_text: str


@dataclass
class PageText:
    number: int  # 1-based
    text: str
    dropped_invisible: list[str] = field(default_factory=list)
    overlays: list[Overlay] = field(default_factory=list)


def _centre(r: pymupdf.Rect) -> pymupdf.Point:
    return pymupdf.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)


def _analyse_drawings(page: pymupdf.Page):
    """Return (coloured fill rects, [(seqno, rect)] of small white masks)."""
    coloured, masks = [], []
    page_area = page.rect.width * page.rect.height
    for d in page.get_drawings():
        fill = d.get("fill")
        if not fill:
            continue
        r = d["rect"]
        if tuple(round(c, 2) for c in fill[:3]) == WHITE_RGB:
            if 0 < r.width * r.height < 0.3 * page_area:  # ignore page backgrounds
                masks.append((d["seqno"], r))
        else:
            coloured.append(r)
    return coloured, masks


def _find_overlays(page: pymupdf.Page, masks) -> list[Overlay]:
    """Text traces carry seqno, so we know what was drawn under vs over a mask."""
    if not masks:
        return []
    traces = page.get_texttrace()
    found = []
    for m_seq, m_rect in masks:
        under, over = [], []
        for t in traces:
            if not m_rect.contains(_centre(pymupdf.Rect(t["bbox"]))):
                continue
            text = "".join(chr(c[0]) for c in t["chars"]).strip()
            if text:
                (under if t["seqno"] < m_seq else over).append(text)
        # A white cell background with text on it is normal layout; it is only an
        # overlay if it hides earlier text (redaction + replacement).
        if over and under:
            found.append(Overlay(page.number + 1, m_rect, " ".join(over), " ".join(under)))
    return found


def _is_overlay_span(span: dict, overlays: list[Overlay]) -> bool:
    c = _centre(pymupdf.Rect(span["bbox"]))
    t = span["text"].strip()
    return any(o.rect.contains(c) and t and t in o.overlay_text for o in overlays)


def _is_invisible(span: dict, coloured: list[pymupdf.Rect]) -> bool:
    if span.get("alpha", 255) == 0:
        return True
    if span.get("color") != WHITE_INT:
        return False
    c = _centre(pymupdf.Rect(span["bbox"]))
    return not any(r.contains(c) for r in coloured)  # white on a dark bar is visible


def extract_pages(path: Path) -> list[PageText]:
    pages: list[PageText] = []
    with pymupdf.open(path) as doc:
        if doc.is_encrypted:
            raise ValueError("PDF is encrypted")
        for page in doc:
            coloured, masks = _analyse_drawings(page)
            overlays = _find_overlays(page, masks)
            lines_out, dropped = [], []
            # Content-stream order (sort=False) keeps label/value pairs together.
            for block in page.get_text("dict", sort=False)["blocks"]:
                for line in block.get("lines", []):
                    parts = []
                    for span in line["spans"]:
                        if _is_overlay_span(span, overlays):
                            continue
                        if _is_invisible(span, coloured):
                            if span["text"].strip():
                                dropped.append(span["text"].strip())
                            continue
                        parts.append(span["text"])
                    text = "".join(parts).rstrip()
                    if text.strip():
                        lines_out.append(text)
            pages.append(PageText(page.number + 1, "\n".join(lines_out), dropped, overlays))
    if sum(len(p.text) for p in pages) < 200:
        log.warning("very little text extracted - scanned PDF? OCR is out of scope")
    return pages


def full_text(pages: list[PageText]) -> str:
    return "\n".join(p.text for p in pages)
