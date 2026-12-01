"""Golden tests on the three SDSs + unit tests per component. The LLM is mocked."""
import json, sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import extraction as ex          # noqa: E402
import llm_validation as lv      # noqa: E402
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


# ---------------------------------------------------------------- LLM validation
TEXT = ("Afdrukdatum: 08.07.2026 herzien op: 20.04.2026\n1.1 Productidentificatie\n"
        "Handelsnaam: BISON KIT TRANSPARANT\n1.2 Gebruik\n2.2 Etiketteringselementen\nGevarenaanduidingen\n"
        "H225 Licht ontvlambaar\nH319 Oogirritatie\nEUH066 Huid\n2.3 Andere gevaren")


class FakeOllama:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def generate(self, **kw):
        self.calls.append(kw)
        return {"response": json.dumps(self.answer)}


def _record(**kw):
    return {"source_file": "x.pdf", "trade_name": "BISON KIT TRANSPARANT", "revision_date": "20/04/2026",
            "hazard_statements": "H225, H319, EUH066", "status": "ok", "warnings": [], **kw}


def _answer(**kw):
    return {"trade_name": "BISON KIT TRANSPARANT", "revision_date": "20/04/2026",
            "hazard_statements": ["H225", "H319", "EUH066"], **kw}


def test_prompt_and_schema_sent():
    client = FakeOllama(_answer())
    lv.validate_record(_record(), TEXT, client)
    call = client.calls[0]
    assert call["format"] == lv.SDSFields.model_json_schema()
    assert call["options"]["temperature"] == 0
    assert "Exclude UFI and other product identifiers" in call["prompt"]
    assert "Handelsnaam: BISON KIT TRANSPARANT" in call["prompt"]       # section 1.1 is in the prompt
    assert "20/04/2026" not in call["prompt"]                          # rule values are never shown


def test_all_fields_agree():
    rec = _record()
    rows = lv.validate_record(rec, TEXT, FakeOllama(_answer(hazard_statements=["H319", "H225", "EUH066"])))
    assert [r["result"] for r in rows] == ["agree"] * 3                 # order of codes does not matter
    assert rec["status"] == "ok"


def test_disagreement_keeps_rule_value_and_flags_review():
    rec = _record()
    lv.validate_record(rec, TEXT, FakeOllama(_answer(revision_date="08/07/2026")))   # the print date
    assert rec["revision_date"] == "20/04/2026"
    assert rec["llm_validation"]["revision_date"] == "disagree"
    assert rec["status"] == "needs_review"


def test_missing_rule_value_filled_only_if_in_source():
    rec = _record(trade_name=None, status="failed")
    lv.validate_record(rec, TEXT, FakeOllama(_answer()))
    assert rec["trade_name"] == "BISON KIT TRANSPARANT" and rec["status"] == "needs_review"
    rec = _record(trade_name=None, status="failed")
    lv.validate_record(rec, TEXT, FakeOllama(_answer(trade_name="Bison Universal Glue")))   # invented
    assert rec["trade_name"] is None and rec["llm_validation"]["trade_name"] == "disagree"


@pytest.mark.parametrize("bad, reason", [
    ({"trade_name": "BIS CONTACT KIT TR BD 100ML*6 NLFR"}, "product identifier"),
    ({"trade_name": "BISBISONCONTACTKIT TRANSPARANTKIT TR BD 100ML*6 NLFR"}, "product identifier"),
    ({"revision_date": "2026-04-20"}, "dd/mm/yyyy"),
    ({"revision_date": "31/02/2026"}, "dd/mm/yyyy"),
    ({"hazard_statements": ["H225", "P210"]}, "format"),
])
def test_pydantic_rejects_outputs_that_break_the_requirements(bad, reason):
    rec = _record()
    lv.validate_record(rec, TEXT, FakeOllama(_answer(**bad)))
    assert rec["llm_validation"].startswith("invalid") and reason in rec["llm_validation"]
    assert rec["trade_name"] == "BISON KIT TRANSPARANT" and rec["status"] == "needs_review"


def test_ollama_unavailable(monkeypatch):
    monkeypatch.setattr(lv, "get_client", lambda: None)
    recs = lv.validate_all([_record()], {"x.pdf": {"text": TEXT}})
    assert recs[0]["llm_validation"].startswith("not run") and recs[0]["status"] == "ok"
