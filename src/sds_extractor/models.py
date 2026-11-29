"""Output schema. One record per SDS document."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator
import re

HAZARD_RE = re.compile(r"^(EUH\d{3}|H\d{3}[A-Za-z]{0,2})$")
DATE_RE = re.compile(r"^\d{2}/\d{2}/\d{4}$")


class FieldResult(BaseModel):
    value: str | None = None
    method: Literal["rule", "llm", "none"] = "none"
    evidence: str | None = Field(None, description="Source text the value was taken from")


class SDSRecord(BaseModel):
    source_file: str
    trade_name: str | None
    trade_name_visible_overlay: str | None = Field(
        None, description="Text printed over the trade name on page 1 (distributor article description), if any"
    )
    revision_date: str | None = Field(None, description="dd/mm/yyyy")
    hazard_statements: str = Field("", description="Comma-separated H/EUH codes from section 2.2")
    hazard_statement_list: list[str] = []
    status: Literal["ok", "needs_review", "failed"] = "ok"
    warnings: list[str] = []
    provenance: dict[str, FieldResult] = {}

    @field_validator("revision_date")
    @classmethod
    def _date_format(cls, v: str | None) -> str | None:
        if v is not None and not DATE_RE.match(v):
            raise ValueError(f"revision_date not in dd/mm/yyyy: {v}")
        return v

    @field_validator("hazard_statement_list")
    @classmethod
    def _codes(cls, v: list[str]) -> list[str]:
        bad = [c for c in v if not HAZARD_RE.match(c)]
        if bad:
            raise ValueError(f"invalid hazard codes: {bad}")
        return v
