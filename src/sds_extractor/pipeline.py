"""Orchestration: one PDF -> one validated SDSRecord, with per-step logging."""
from __future__ import annotations

import csv
import json
import logging
import platform
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .extract import (
    Config,
    extract_hazard_statements,
    extract_revision_date,
    extract_trade_name,
    get_section,
)
from .models import FieldResult, SDSRecord
from .pdf_text import extract_pages, full_text

log = logging.getLogger("sds_extractor")


# ---------------------------------------------------------------------- logging
class JsonFormatter(logging.Formatter):
    STD = set(vars(logging.makeLogRecord({})))

    def format(self, r: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(r.created, timezone.utc).isoformat(),
            "level": r.levelname,
            "logger": r.name,
            "msg": r.getMessage(),
        }
        payload.update({k: v for k, v in vars(r).items() if k not in self.STD})
        return json.dumps(payload, ensure_ascii=False, default=str)


def setup_logging(log_dir: Path, run_id: str, verbose: bool = False) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"run_{run_id}.jsonl"
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.DEBUG)
    fh = logging.FileHandler(path, encoding="utf-8")
    fh.setFormatter(JsonFormatter())
    fh.setLevel(logging.DEBUG)
    ch = logging.StreamHandler(sys.stderr)
    ch.setFormatter(logging.Formatter("%(levelname)-7s %(message)s"))
    ch.setLevel(logging.DEBUG if verbose else logging.INFO)
    root.addHandler(fh)
    root.addHandler(ch)
    return path


# --------------------------------------------------------------------- per file
def process_file(path: Path, cfg: Config, use_llm: bool, llm_model: str) -> SDSRecord:
    ctx = {"file": path.name}
    t0 = time.perf_counter()
    pages = extract_pages(path)
    text = full_text(pages)
    dropped = [d for p in pages for d in p.dropped_invisible]
    log.debug("parsed pdf", extra={**ctx, "pages": len(pages), "chars": len(text)})
    if dropped:
        log.info("dropped invisible text", extra={**ctx, "dropped": sorted(set(dropped))})
    overlays = [o for p in pages for o in p.overlays]
    for o in overlays:
        log.debug("overlay detected", extra={**ctx, "page": o.page,
                  "overlay_text": o.overlay_text, "covered_text": o.covered_text})
    if overlays:
        distinct = sorted({(o.covered_text, o.overlay_text) for o in overlays})
        log.info(f"{len(overlays)} overlay(s) on {len({o.page for o in overlays})} page(s)",
                 extra={**ctx, "distinct_overlays": distinct})

    warnings: list[str] = []
    prov: dict[str, FieldResult] = {}

    # Trade name: rules first, LLM only when ambiguous or missing
    tn = extract_trade_name(text, cfg)
    visible_overlay = None
    if tn.value:
        hits = [o for o in overlays if tn.value in o.covered_text]
        if hits:
            visible_overlay = hits[0].overlay_text
            tn.warnings.append(
                f"trade name is visually covered on {len({o.page for o in hits})} page(s) by "
                f"{visible_overlay!r} (looks like a distributor article description); "
                f"returned the underlying manufacturer name from the text layer"
            )
    method = "rule" if tn.value else "none"
    if use_llm and (not tn.value or len(tn.candidates) > 1):
        from .llm import resolve_trade_name

        sec = get_section(text, cfg.section_1_1, cfg.section_1_2) or text[:3000]
        name, ev = resolve_trade_name(sec, tn.candidates, llm_model)
        if name:
            tn.value, tn.evidence, method = name, ev, "llm"
    prov["trade_name"] = FieldResult(value=tn.value, method=method, evidence=tn.evidence)
    warnings += [f"trade_name: {w}" for w in tn.warnings]

    rd = extract_revision_date(text, cfg)
    prov["revision_date"] = FieldResult(
        value=rd.value, method="rule" if rd.value else "none", evidence=rd.evidence
    )
    warnings += [f"revision_date: {w}" for w in rd.warnings]
    log.debug("other dates seen (not used)", extra={**ctx, "dates": rd.candidates})

    hz = extract_hazard_statements(text, cfg)
    codes: list[str] = hz.value or []
    prov["hazard_statements"] = FieldResult(
        value=", ".join(codes), method="rule", evidence=hz.evidence
    )
    warnings += [f"hazard_statements: {w}" for w in hz.warnings]

    for f, fr in prov.items():
        log.info(
            f"{f} = {fr.value!r}",
            extra={**ctx, "field": f, "method": fr.method, "evidence": fr.evidence},
        )
    for w in warnings:
        log.warning(w, extra=ctx)

    missing = [f for f in ("trade_name", "revision_date") if not prov[f].value]
    status = "failed" if missing else ("needs_review" if warnings else "ok")
    rec = SDSRecord(
        source_file=path.name,
        trade_name=tn.value,
        trade_name_visible_overlay=visible_overlay,
        revision_date=rd.value,
        hazard_statements=", ".join(codes),
        hazard_statement_list=codes,
        status=status,
        warnings=warnings,
        provenance=prov,
    )
    log.info(
        f"done: {status}",
        extra={**ctx, "status": status, "ms": round((time.perf_counter() - t0) * 1000)},
    )
    return rec


# ---------------------------------------------------------------------- run all
def _git_commit() -> str | None:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], stderr=subprocess.DEVNULL, text=True
        ).strip()
    except Exception:
        return None


def run(
    input_dir: Path,
    out_dir: Path,
    log_dir: Path,
    use_llm: bool = False,
    llm_model: str = "qwen2.5:7b-instruct",
    verbose: bool = False,
) -> list[SDSRecord]:
    run_id = datetime.now().strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6]
    log_path = setup_logging(log_dir, run_id, verbose)
    cfg = Config.load()
    files = sorted(input_dir.glob("*.pdf"))
    log.info(f"run {run_id}: {len(files)} file(s) from {input_dir}", extra={"run_id": run_id})

    records: list[SDSRecord] = []
    for f in files:
        try:
            records.append(process_file(f, cfg, use_llm, llm_model))
        except Exception as exc:  # one bad file must not stop the batch
            log.exception("extraction failed", extra={"file": f.name})
            records.append(
                SDSRecord(source_file=f.name, trade_name=None, status="failed",
                          warnings=[f"exception: {exc}"])
            )

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "sds_extracted.json").write_text(
        json.dumps([r.model_dump() for r in records], indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    with open(out_dir / "sds_extracted.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["source_file", "trade_name", "trade_name_visible_overlay", "revision_date",
                    "hazard_statements", "status", "warnings"])
        for r in records:
            w.writerow([r.source_file, r.trade_name, r.trade_name_visible_overlay, r.revision_date, r.hazard_statements,
                        r.status, " | ".join(r.warnings)])

    manifest = {
        "run_id": run_id,
        "started_files": len(files),
        "status_counts": {s: sum(r.status == s for r in records) for s in ("ok", "needs_review", "failed")},
        "tool_version": __version__,
        "git_commit": _git_commit(),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "llm": {"enabled": use_llm, "model": llm_model if use_llm else None,
                "temperature": 0, "num_ctx": 4096, "seed": 42},
        "log_file": str(log_path),
    }
    (log_dir / f"run_{run_id}_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    log.info(f"finished: {manifest['status_counts']}", extra={"run_id": run_id})
    return records
