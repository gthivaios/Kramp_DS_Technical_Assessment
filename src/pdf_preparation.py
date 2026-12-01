"""Component 1 - PDF preparation: notebook sections 1-6, logged like the notebook cell outputs.

Run on its own to see the log:   python src/pdf_preparation.py
"""
import logging, re
from datetime import datetime
from pathlib import Path

import pandas as pd
import pymupdf

ROOT = Path(__file__).resolve().parents[1]
DATA, LOGS = ROOT / "data", ROOT / "logs"
WHITE = (1.0, 1.0, 1.0)
log = logging.getLogger("pdf_preparation")


def short(name):
    return Path(name).stem.split("-")[-1]


def table(df):
    return df.to_string(max_colwidth=120)


def snippet(text, n=350):
    i = text.find("1.1")
    return text[i:i + n] if i >= 0 else "<'1.1' not found>"


def centre(bbox):
    r = pymupdf.Rect(bbox)
    return pymupdf.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)


def spans(page, y_max=260):
    rows = [{"y": round(s["bbox"][1]), "x": round(s["bbox"][0]), "font": s["font"], "size": round(s["size"], 1),
             "color": f"#{s['color']:06x}", "text": s["text"]}
            for b in page.get_text("dict", sort=False)["blocks"] for l in b.get("lines", []) for s in l["spans"]
            if s["bbox"][1] < y_max and s["text"].strip()]
    return pd.DataFrame(rows)


def white_masks(page):
    return [(d["seqno"], d["rect"]) for d in page.get_drawings()
            if d.get("fill") and tuple(round(c, 2) for c in d["fill"][:3]) == WHITE
            and 0 < d["rect"].get_area() < 0.3 * page.rect.get_area()]


def trace_rows(page, rect):
    return [{"seqno": t["seqno"], "font": t["font"], "text": "".join(chr(c[0]) for c in t["chars"]).strip()}
            for t in page.get_texttrace() if rect.contains(centre(t["bbox"]))]


def find_overlays(page):
    """A white mask that hides earlier text and has later text on top."""
    found = []
    for seq, rect in white_masks(page):
        rows = trace_rows(page, rect)
        under = [r["text"] for r in rows if r["seqno"] < seq and r["text"]]
        over = [r["text"] for r in rows if r["seqno"] > seq and r["text"]]
        if under and over:
            found.append({"page": page.number + 1, "bbox": list(rect),
                          "covered": " ".join(under), "overlay": " ".join(over)})
    return found


def clean_text(page, overlays):
    """Drop overlay text and invisible white text (keep white text on coloured bars)."""
    fills = [d["rect"] for d in page.get_drawings() if d.get("fill") and min(d["fill"][:3]) < 0.95]
    lines, dropped = [], []
    for block in page.get_text("dict", sort=False)["blocks"]:
        for line in block.get("lines", []):
            parts = []
            for s in line["spans"]:
                c, t = centre(s["bbox"]), s["text"].strip()
                if any(t and t in o["overlay"] and pymupdf.Rect(o["bbox"]).contains(c) for o in overlays):
                    continue
                if s["color"] == 0xFFFFFF and not any(f.contains(c) for f in fills):
                    dropped.append(t)
                    continue
                parts.append(s["text"])
            if "".join(parts).strip():
                lines.append("".join(parts).rstrip())
    return "\n".join(lines), dropped


def prepare_pdf(path):
    """Clean text + overlays of one PDF (no logging)."""
    texts, overlays, dropped = [], [], []
    for page in pymupdf.open(path):
        o = find_overlays(page)
        text, d = clean_text(page, o)
        texts.append(text)
        overlays += o
        dropped += d
    return {"source_file": path.name, "text": "\n".join(texts), "overlays": overlays, "dropped_invisible": dropped}


def prepare_all(pdfs):
    """Runs notebook steps 1-6 on all PDFs and logs each step's output. Returns {file name: prepared}."""
    docs = {}
    for p in pdfs:
        try:
            docs[p.name] = pymupdf.open(p)
        except Exception:
            log.exception(f"[{p.name}] cannot be opened; skipped")
    pdfs = [p for p in pdfs if p.name in docs]

    rows = []
    for name, doc in docs.items():
        chars = sum(len(pg.get_text()) for pg in doc)
        rows.append({"file": name, "pages": doc.page_count, "producer": doc.metadata.get("producer"),
                     "creator": doc.metadata.get("creator"), "chars": chars,
                     "chars/page": chars // doc.page_count, "encrypted": doc.is_encrypted})
    log.info("## 1. Inventory\n" + table(pd.DataFrame(rows)))

    out = []
    for name, doc in docs.items():
        out += [f"===== {name}  [default order]", snippet(doc[0].get_text()),
                f"----- {name}  [sort=True]", snippet(doc[0].get_text(sort=True)), ""]
    log.info("## 2. Naive text extraction\n" + "\n".join(out))

    log.info("## 3. What the page actually looks like\n(page images are shown in the notebook only)")

    for name, doc in docs.items():
        log.info(f"## 4. Text spans: font, colour, position - {name}, page 1\n" + table(spans(doc[0])))

    out = []
    for name, doc in docs.items():
        page = doc[0]
        out.append(f"===== {name}, page 1")
        for seq, rect in white_masks(page):
            rows = trace_rows(page, rect)
            if rows:
                out.append(f"white rectangle seqno={seq}  rect={[round(v) for v in rect]}")
                for r in rows:
                    where = "UNDER (hidden)" if r["seqno"] < seq else "OVER (visible)"
                    out.append(f"   {where:15} seqno={r['seqno']:<4} {r['font']:<22} {r['text']!r}")
    log.info("## 5. Drawing order: finding overlays\n" + "\n".join(out))

    prepared = {p.name: prepare_pdf(p) for p in pdfs}
    ov = pd.DataFrame([{"file": short(n), **o} for n, p in prepared.items() for o in p["overlays"]])
    if len(ov):
        for col in ("covered", "overlay"):
            ov[col] = ov[col].str.replace(r"\s*\d+/\d+$", "", regex=True)   # group "www.bison.net 3/13"
        grouped = ov.groupby(["file", "covered", "overlay"]).page.agg(pages="count", first="min", last="max")
        log.info("## 5. Overlays per file\n" + table(grouped))
    else:
        log.info("## 5. Overlays per file\nno overlays")

    lines = [f"{n}: {len(p['text']):>6} chars, dropped invisible: {sorted(set(p['dropped_invisible']))[:4]}"
             for n, p in prepared.items()]
    log.info("## 6. Clean text\n" + "\n".join(lines))
    return prepared


def find_pdfs():
    """The SDS PDFs in data/; stops with a clear message if there are none."""
    pdfs = sorted(DATA.glob("*.pdf"))
    if not pdfs:
        logging.getLogger("pipeline").error(f"No PDF files in {DATA}. Copy the SDS PDFs into data/ and run again.")
        raise SystemExit(1)
    logging.getLogger("pipeline").info(f"{len(pdfs)} PDF(s) in {DATA}")
    return pdfs


def setup_logging(script):
    """All scripts write to the same log file; each run is appended under its own header."""
    LOGS.mkdir(exist_ok=True)
    path = LOGS / "pipeline.log"
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(name)s | %(levelname)s | %(message)s",
                        handlers=[logging.FileHandler(path, mode="a", encoding="utf-8"), logging.StreamHandler()])
    logging.getLogger("pipeline").info(f"{'=' * 30} RUN {datetime.now():%Y-%m-%d %H:%M:%S} - {script} {'=' * 30}")
    return path


if __name__ == "__main__":
    setup_logging("pdf_preparation.py")
    prepare_all(find_pdfs())
