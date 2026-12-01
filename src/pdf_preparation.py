"""Component 1 - PDF preparation (notebook sections 1-6).

python src/pdf_preparation.py --input data --output prepared --logs logs
"""
import argparse, json, logging, re
from datetime import datetime
from pathlib import Path

import pymupdf

log = logging.getLogger("pdf_preparation")
WHITE = (1.0, 1.0, 1.0)


def centre(bbox):
    r = pymupdf.Rect(bbox)
    return pymupdf.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)


def snippet(text, n=300):
    i = text.find("1.1")
    return text[i:i + n] if i >= 0 else "<1.1 not found>"


def find_overlays(page):
    """Step 5: a white mask that hides earlier text and has later text on top."""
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
    """Step 6: drop overlay text and invisible white text (keep white text on coloured bars)."""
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


def prepare_pdf(path, preview_dir=None):
    doc = pymupdf.open(path)
    name, p1 = path.name, doc[0]

    # 1. inventory
    chars = sum(len(p.get_text()) for p in doc)
    log.info(f"[{name}] 1 inventory: {doc.page_count} pages, {chars} chars, "
             f"producer={doc.metadata.get('producer')!r}, creator={doc.metadata.get('creator')!r}")

    # 2. naive extraction: content-stream order vs reading order
    log.info(f"[{name}] 2 naive (stream order):\n{snippet(p1.get_text())}")
    log.info(f"[{name}] 2 naive (sort=True):\n{snippet(p1.get_text(sort=True))}")

    # 3. render the top of page 1
    if preview_dir:
        preview_dir.mkdir(parents=True, exist_ok=True)
        png = preview_dir / f"{path.stem}_p1.png"
        p1.get_pixmap(dpi=90, clip=pymupdf.Rect(0, 0, p1.rect.width, 260)).save(png)
        log.info(f"[{name}] 3 render: {png}")

    # 4. spans in the page-1 header: font, colour, text
    for b in p1.get_text("dict", sort=False)["blocks"]:
        for l in b.get("lines", []):
            for s in l["spans"]:
                if s["bbox"][1] < 260 and s["text"].strip():
                    log.info(f"[{name}] 4 span y={s['bbox'][1]:.0f} {s['font']} #{s['color']:06x} {s['text']!r}")

    # 5 + 6. overlays and clean text per page
    pages = []
    for page in doc:
        overlays = find_overlays(page)
        text, dropped = clean_text(page, overlays)
        pages.append({"page": page.number + 1, "text": text, "overlays": overlays, "dropped_invisible": dropped})
    seen = {(re.sub(r"\s*\d+/\d+$", "", o["overlay_text"]), o["covered_text"]) for p in pages for o in p["overlays"]}
    for over, covered in seen:
        log.info(f"[{name}] 5 overlay: {over!r} covers {covered!r}")
    log.info(f"[{name}] 6 clean text, section 1.1:\n{snippet(pages[0]['text'])}")

    return {"source_file": name, "page_count": doc.page_count, "pages": pages}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", type=Path, default=Path("data"))
    ap.add_argument("--output", type=Path, default=Path("prepared"))
    ap.add_argument("--logs", type=Path, default=Path("logs"))
    ap.add_argument("--run-id", default=datetime.now().strftime("%Y%m%dT%H%M%S"))
    args = ap.parse_args()

    args.logs.mkdir(exist_ok=True)
    args.output.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s",
                        handlers=[logging.FileHandler(args.logs / f"pdf_preparation_{args.run_id}.log", encoding="utf-8"),
                                  logging.StreamHandler()])

    for pdf in sorted(args.input.glob("*.pdf")):
        try:
            result = prepare_pdf(pdf, args.output / "previews")
            (args.output / f"{pdf.stem}.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            log.exception(f"[{pdf.name}] failed")


if __name__ == "__main__":
    main()
