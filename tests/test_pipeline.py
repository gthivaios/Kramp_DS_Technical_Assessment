"""Golden tests (expected values checked by hand against the PDFs) + unit tests."""
import json
from pathlib import Path

import pytest

from sds_extractor.extract import (
    Config,
    _parse_date,
    extract_hazard_statements,
    extract_revision_date,
    extract_trade_name,
)
from sds_extractor.pipeline import process_file

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = json.loads((ROOT / "tests" / "expected.json").read_text())
CFG = Config.load()


@pytest.mark.parametrize("fname", sorted(EXPECTED))
def test_golden(fname):
    pdf = ROOT / "data" / fname
    if not pdf.exists():
        pytest.skip("sample PDF not present")
    rec = process_file(pdf, CFG, use_llm=False, llm_model="")
    exp = EXPECTED[fname]
    assert rec.trade_name == exp["trade_name"]
    assert rec.revision_date == exp["revision_date"]
    assert rec.hazard_statements == exp["hazard_statements"]


def test_date_formats():
    assert _parse_date("21-7-2026").strftime("%d/%m/%Y") == "21/07/2026"
    assert _parse_date("15.07.2026").strftime("%d/%m/%Y") == "15/07/2026"
    assert _parse_date("2026-04-20").strftime("%d/%m/%Y") == "20/04/2026"
    assert _parse_date("31.02.2026") is None


def test_print_date_is_not_revision_date():
    text = "Afdrukdatum: 08.07.2026  Versienummer 43  herzien op: 20.04.2026"
    assert extract_revision_date(text, CFG).value == "20/04/2026"


def test_value_before_label_layout():
    text = "21-7-2026 (Datum herziening)\n21-7-2026 (Afdrukdatum)"
    assert extract_revision_date(text, CFG).value == "21/07/2026"


def test_only_section_2_2_codes_and_no_p_codes():
    text = (
        "2.1 Indeling\nH314 Skin Corr.\n"
        "2.2 Etiketteringselementen\n· Gevarenaanduidingen\nH225 Licht ontvlambaar\n"
        "P210 Verwijderd houden\nH361f Verdacht\n"
        "2.3 Andere gevaren\nRUBRIEK 3\nH400 component"
    )
    assert extract_hazard_statements(text, CFG).value == ["H225", "H361f"]


def test_two_column_trade_name_excludes_ufi():
    text = "1.1. Productidentificatie\nHandelsnaam\n: Foo Cleaner 5L\nUFI\n: F880-50PP\n1.2. Gebruik"
    assert extract_trade_name(text, CFG).value == "Foo Cleaner 5L"


def test_overlay_detected():
    for fname, exp in EXPECTED.items():
        pdf = ROOT / "data" / fname
        if pdf.exists():
            rec = process_file(pdf, CFG, use_llm=False, llm_model="")
            assert rec.trade_name_visible_overlay == exp["trade_name_visible_overlay"]


def test_llm_answer_must_be_grounded(monkeypatch):
    import sys, types
    from sds_extractor import llm

    fake = types.SimpleNamespace(
        generate=lambda **kw: {"response": json.dumps({"trade_name": "Invented Name", "evidence": "x"})}
    )
    monkeypatch.setitem(sys.modules, "ollama", fake)
    assert llm.resolve_trade_name("Handelsnaam: Real Name", []) == (None, None)

    fake.generate = lambda **kw: {"response": json.dumps({"trade_name": "Real Name", "evidence": "Handelsnaam: Real Name"})}
    assert llm.resolve_trade_name("Handelsnaam: Real Name", [])[0] == "Real Name"
