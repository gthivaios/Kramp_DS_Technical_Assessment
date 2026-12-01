"""Golden tests on the three SDSs + unit tests per component. The LLM is mocked."""
import json, sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import extraction as ex          # noqa: E402
import llm_fallback as lf        # noqa: E402
import pdf_preparation as prep   # noqa: E402

EXPECTED = json.loads((ROOT / "tests" / "expected.json").read_text())


@pytest.mark.parametrize("fname", sorted(EXPECTED))
def test_golden(fname):
    pdf = ROOT / "data" / fname
    if not pdf.exists():
        pytest.skip("sample PDF not present in data/")
    rec = ex.extract_record(prep.prepare_pdf(pdf))
    exp = EXPECTED[fname]
    assert (rec["trade_name"], rec["revision_date"], rec["hazard_statements"], rec["trade_name_visible_overlay"]) == \
           (exp["trade_name"], exp["revision_date"], exp["hazard_statements"], exp["trade_name_visible_overlay"])


def _prepared(text):
    return {"source_file": "x.pdf", "text": text, "overlays": []}


def test_date_formats():
    assert ex.parse_date("21-7-2026").strftime("%d/%m/%Y") == "21/07/2026"
    assert ex.parse_date("15.07.2026").strftime("%d/%m/%Y") == "15/07/2026"
    assert ex.parse_date("31.02.2026") is None


def test_print_date_is_not_revision_date():
    text = "1.1 x\nHandelsnaam: A\n1.2\nAfdrukdatum: 08.07.2026  herzien op: 20.04.2026"
    assert ex.extract_record(_prepared(text))["revision_date"] == "20/04/2026"


def test_value_before_label_layout():
    text = "1.1 x\nHandelsnaam: A\n1.2\n21-7-2026 (Datum herziening)\n21-7-2026 (Afdrukdatum)"
    assert ex.extract_record(_prepared(text))["revision_date"] == "21/07/2026"


def test_only_section_2_2_codes_and_no_p_codes():
    text = ("2.1 Indeling\nH314 Skin Corr.\n2.2 Etiketteringselementen\n· Gevarenaanduidingen\n"
            "H225 Licht ontvlambaar\nP210 Verwijderd houden\nH361f Verdacht\n2.3 Andere gevaren\nRUBRIEK 3\nH400")
    assert ex.extract_record(_prepared(text))["hazard_statements"] == "H225, H361f"


def test_two_column_trade_name_excludes_ufi():
    text = "1.1. Productidentificatie\nHandelsnaam\n: Foo Cleaner 5L\nUFI\n: F880-50PP\n1.2. Gebruik"
    assert ex.extract_record(_prepared(text))["trade_name"] == "Foo Cleaner 5L"


# ---------------------------------------------------------------- LLM fallback
GARBLED = "BISBISONCONTACTKIT TRANSPARANTKIT TR BD 100ML*6 NLFR"
SECTION = "1.1 Productidentificatie\nHandelsnaam: BISON KIT TRANSPARANT\n1.2 Gebruik"


def test_garbled_answer_rejected_even_when_grounded():
    raw = f"· 1.1 Productidentificatie\n· Handelsnaam: {GARBLED}"
    assert lf.is_grounded(GARBLED, [], raw)
    assert lf.validate(GARBLED, [], raw) == "looks like a product identifier (pack size)"


def test_identifier_patterns():
    assert lf.looks_like_identifier("BIS CONTACT KIT TR BD 100ML*6 NLFR")
    assert lf.looks_like_identifier("GRF SILICONE S-200 TR CQ 300ML*12 L001")
    for ok in ["BISON KIT TRANSPARANT", "Super Silicone Kitchen", "Kroon-Oil Fuel Optimix 2T"]:
        assert lf.looks_like_identifier(ok) is None, ok


def test_answer_spanning_two_lines_not_grounded():
    assert not lf.is_grounded("Foo Cleaner Pro", [], "Handelsnaam: Foo\nCleaner Pro")


class FakeOllama:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def generate(self, **kw):
        self.calls.append(kw)
        return {"response": json.dumps(self.answer)}


def _record(**kw):
    return {"source_file": "x.pdf", "trade_name": "BISON KIT TRANSPARANT", "revision_date": "20/04/2026",
            "status": "ok", "warnings": [], "trade_name_candidates": ["BISON KIT TRANSPARANT"],
            "trade_name_visible_overlay": "BIS CONTACT KIT TR BD 100ML*6 NLFR", **kw}


def test_choose_mode_uses_enum_and_rejects_overlay(monkeypatch):
    monkeypatch.setattr(lf, "FORCE", True)
    client = FakeOllama({"trade_name": "BIS CONTACT KIT TR BD 100ML*6 NLFR", "reason": "visible"})
    out = lf.resolve_trade_name(_record(), SECTION, client)
    assert client.calls[0]["format"]["properties"]["trade_name"]["enum"] == \
           ["BISON KIT TRANSPARANT", "BIS CONTACT KIT TR BD 100ML*6 NLFR", None]
    assert out["trade_name"] == "BISON KIT TRANSPARANT" and out["status"] == "needs_review"


def test_llm_agrees_with_rule(monkeypatch):
    monkeypatch.setattr(lf, "FORCE", True)
    out = lf.resolve_trade_name(_record(), SECTION, FakeOllama({"trade_name": "BISON KIT TRANSPARANT", "reason": ""}))
    assert out["status"] == "ok"


def test_llm_fills_missing_name_and_flags_review():
    rec = _record(trade_name=None, trade_name_candidates=[], trade_name_visible_overlay=None, status="failed")
    out = lf.resolve_trade_name(rec, SECTION, FakeOllama({"trade_name": "BISON KIT TRANSPARANT", "evidence": ""}))
    assert out["trade_name"] == "BISON KIT TRANSPARANT" and out["status"] == "needs_review"


def test_invented_name_rejected():
    rec = _record(trade_name=None, trade_name_candidates=[], trade_name_visible_overlay=None, status="failed")
    out = lf.resolve_trade_name(rec, SECTION, FakeOllama({"trade_name": "Bison Universal Glue", "evidence": "?"}))
    assert out["trade_name"] is None and "not grounded" in out["warnings"][-1]
