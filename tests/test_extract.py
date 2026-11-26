import os
from pathlib import Path

import pymupdf
import pytest

os.environ["PROCURA_OFFLINE"] = "1"

from procura.extract import extract_bid, extract_spec, verify_on_page  # noqa: E402

DOCS = Path(__file__).resolve().parents[1] / "data" / "project_alpha" / "docs"


def test_vendor_a_traps_are_found(tmp_path):
    b = extract_bid(DOCS / "VendorA_quote.pdf", tmp_path)
    assert b["offered"]["sccr_ka"] == 50
    assert b["evidence"]["sccr_ka"]["page"] == 3
    assert b["freight_included"] is False
    assert any("Freight FOB" in e["text"] for e in b["exclusions"])
    assert sum(l["qty"] * l["unit_usd"] for l in b["lines"]) == 310000
    assert b["arithmetic_ok"] is True


def test_exclusion_hidden_on_last_page(tmp_path):
    b = extract_bid(DOCS / "VendorC_quote.pdf", tmp_path)
    ex = [e for e in b["exclusions"] if "Startup" in e["text"]]
    assert ex and ex[0]["page"] == 4
    assert b["delivery_weeks"] == 22


def test_spec_requirements(tmp_path):
    s = extract_spec(DOCS / "Spec_26_23_00.pdf", tmp_path)
    by = {r["field"]: r for r in s["requirements"]}
    assert by["sccr_ka"]["value"] == 65 and by["sccr_ka"]["mandatory"]
    assert by["warranty_months"]["mandatory"] is False


def test_made_up_evidence_is_rejected():
    pages = ["Short-circuit rating (SCCR): 50 kA", "nothing here"]
    assert verify_on_page(pages, {"page": 1, "quote": "Short-circuit rating (SCCR): 50 kA"}, 50)
    assert not verify_on_page(pages, {"page": 1, "quote": "Short-circuit rating (SCCR): 65 kA"}, 65)
    assert not verify_on_page(pages, {"page": 2, "quote": "Short-circuit rating (SCCR): 50 kA"}, 50)
    assert not verify_on_page(pages, {"page": 9, "quote": "anything"}, None)


def test_wrong_total_is_flagged(tmp_path):
    pdf = tmp_path / "bad.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((60, 80), "Vendor X (sample) - Quote\n\nWidget A        1     $1,000\nWidget B        1     $2,000\n"
                               "Total                $4,000\nDelivery: 6 weeks", fontsize=10)
    doc.save(pdf)
    b = extract_bid(pdf, tmp_path / "cache")
    assert b["arithmetic_ok"] is False
    assert any("add to" in c for c in b["extraction"]["checks"])


@pytest.mark.parametrize("name", ["vendor_a", "vendor_b", "vendor_c"])
def test_pdf_extraction_matches_answer_key(name, tmp_path):
    import json
    key = json.loads((DOCS.parent / "bids" / f"{name}.json").read_text())
    b = extract_bid(DOCS / key["file"], tmp_path)
    assert b["offered"] == key["offered"]
    assert b["delivery_weeks"] == key["delivery_weeks"]
    assert b["freight_included"] == key["freight_included"]
    assert [(l["unit_usd"], l["page"]) for l in b["lines"]] == [(l["unit_usd"], l["page"]) for l in key["lines"]]
