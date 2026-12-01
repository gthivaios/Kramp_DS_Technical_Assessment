"""Golden tests on the three SDSs + unit tests per component.
The LLM is mocked: these tests check the fallback logic, not a model."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import extraction as ex          # noqa: E402
import llm_fallback as lf        # noqa: E402
import pdf_preparation as prep   # noqa: E402

EXPECTED = json.loads((ROOT / "tests" / "expected.json").read_text())


def _pdf(name):
    p = ROOT / "data" / name
    if not p.exists():
        pytest.skip("sample PDF not present in data/")
    return p


# ----------------------------------------------------------- components 1 + 2: golden
@pytest.mark.parametrize("fname", sorted(EXPECTED))
def test_golden(fname):
    rec = ex.extract_record(prep.prepare_pdf(_pdf(fname)))
    exp = EXPECTED[fname]
    assert rec["trade_name"] == exp["trade_name"]
    assert rec["revision_date"] == exp["revision_date"]
    assert rec["hazard_statements"] == exp["hazard_statements"]
    assert rec["trade_name_visible_overlay"] == exp["trade_name_visible_overlay"]


# ------------------------------------------------------------- component 2: units
def test_date_formats():
    assert ex.parse_eu_date("21-7-2026").strftime("%d/%m/%Y") == "21/07/2026"
    assert ex.parse_eu_date("15.07.2026").strftime("%d/%m/%Y") == "15/07/2026"
    assert ex.parse_eu_date("2026-04-20").strftime("%d/%m/%Y") == "20/04/2026"
    assert ex.parse_eu_date("31.02.2026") is None


def test_print_date_is_not_revision_date():
    text = "Afdrukdatum: 08.07.2026  Versienummer 43  herzien op: 20.04.2026"
    assert ex.extract_revision_date(text)["value"] == "20/04/2026"


def test_value_before_label_layout():
    text = "21-7-2026 (Datum herziening)\n21-7-2026 (Afdrukdatum)"
    assert ex.extract_revision_date(text)["value"] == "21/07/2026"


def test_only_section_2_2_codes_and_no_p_codes():
    text = ("2.1 Indeling\nH314 Skin Corr.\n2.2 Etiketteringselementen\n· Gevarenaanduidingen\n"
            "H225 Licht ontvlambaar\nP210 Verwijderd houden\nH361f Verdacht\n"
            "2.3 Andere gevaren\nRUBRIEK 3\nH400 component")
    assert ex.extract_hazard_statements(text)["value"] == ["H225", "H361f"]


def test_two_column_trade_name_excludes_ufi():
    text = "1.1. Productidentificatie\nHandelsnaam\n: Foo Cleaner 5L\nUFI\n: F880-50PP\n1.2. Gebruik"
    assert ex.extract_trade_name(text, [])["value"] == "Foo Cleaner 5L"


# ------------------------------------------------------------- component 3: LLM
GARBLED = "BISBISONCONTACTKIT TRANSPARANTKIT TR BD 100ML*6 NLFR"


def test_garbled_answer_rejected_even_when_grounded():
    # naive (sort=True) text contains the interleaved line, so grounding alone passes...
    raw_section = f"· 1.1 Productidentificatie\n· Handelsnaam: {GARBLED}"
    assert lf.is_grounded(GARBLED, [], raw_section)
    # ...but post-validation catches it
    assert lf.validate(GARBLED, [], raw_section) == "looks like a product identifier (pack size)"


def test_identifier_patterns():
    assert lf.looks_like_identifier("BIS CONTACT KIT TR BD 100ML*6 NLFR")
    assert lf.looks_like_identifier("GRF SILICONE S-200 TR CQ 300ML*12 L001")
    for ok in ["BISON KIT TRANSPARANT", "Super Silicone Kitchen", "Kroon-Oil Fuel Optimix 2T"]:
        assert lf.looks_like_identifier(ok) is None, ok


def test_answer_spanning_two_lines_not_grounded():
    section = "Handelsnaam: Foo\nCleaner Pro"
    assert not lf.is_grounded("Foo Cleaner Pro", [], section)


class FakeOllama:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def generate(self, **kw):
        self.calls.append(kw)
        return {"response": json.dumps(self.answer)}


@pytest.fixture
def prepared_dir(tmp_path):
    doc = {"source_file": "x.pdf", "pages": [{"page": 1, "overlays": [], "dropped_invisible": [],
           "text": "1.1 Productidentificatie\nHandelsnaam: BISON KIT TRANSPARANT\n1.2 Gebruik"}]}
    (tmp_path / "x.json").write_text(json.dumps(doc))
    return tmp_path


def _record(**kw):
    base = {"source_file": "x.pdf", "trade_name": "BISON KIT TRANSPARANT", "revision_date": "20/04/2026",
            "status": "ok", "warnings": [], "trade_name_candidates": ["BISON KIT TRANSPARANT"],
            "trade_name_visible_overlay": "BIS CONTACT KIT TR BD 100ML*6 NLFR",
            "provenance": {"trade_name": {"method": "rule", "evidence": None}}}
    return {**base, **kw}


def test_choose_mode_uses_enum_and_rejects_overlay(prepared_dir):
    client = FakeOllama({"trade_name": "BIS CONTACT KIT TR BD 100ML*6 NLFR", "reason": "visible"})
    out = lf.process(_record(), prepared_dir, client, "m", force=True, dry_run=False)
    enum = client.calls[0]["format"]["properties"]["trade_name"]["enum"]
    assert enum == ["BISON KIT TRANSPARANT", "BIS CONTACT KIT TR BD 100ML*6 NLFR", None]
    assert out["llm"]["mode"] == "choose" and not out["llm"]["accepted"]
    assert out["trade_name"] == "BISON KIT TRANSPARANT"          # rule value kept
    assert out["status"] == "needs_review"


def test_llm_agrees_with_rule(prepared_dir):
    client = FakeOllama({"trade_name": "BISON KIT TRANSPARANT", "reason": "manufacturer name"})
    out = lf.process(_record(), prepared_dir, client, "m", force=True, dry_run=False)
    assert out["llm"]["accepted"] and out["status"] == "ok"


def test_llm_fills_missing_name_and_flags_review(prepared_dir):
    client = FakeOllama({"trade_name": "BISON KIT TRANSPARANT", "evidence": "Handelsnaam: BISON KIT TRANSPARANT"})
    rec = _record(trade_name=None, trade_name_candidates=[], trade_name_visible_overlay=None, status="failed")
    out = lf.process(rec, prepared_dir, client, "m", force=False, dry_run=False)
    assert out["llm"]["mode"] == "extract"
    assert out["trade_name"] == "BISON KIT TRANSPARANT"
    assert out["provenance"]["trade_name"]["method"] == "llm"
    assert out["status"] == "needs_review"


def test_invented_name_rejected(prepared_dir):
    client = FakeOllama({"trade_name": "Bison Universal Glue", "evidence": "?"})
    rec = _record(trade_name=None, trade_name_candidates=[], trade_name_visible_overlay=None, status="failed")
    out = lf.process(rec, prepared_dir, client, "m", force=False, dry_run=False)
    assert out["trade_name"] is None
    assert out["llm"]["rejection_reason"] == "not grounded in the source text"
