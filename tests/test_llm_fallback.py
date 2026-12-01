"""Tests the LLM fallback offline by faking the provider response. Checks that grounded items are accepted and invented ones are discarded.
Run:  python -m tests.test_llm_fallback"""
import json, os
from app import llm, extract

# An invoice whose item table the rules cannot read (description and amounts on separate lines).
TEXT = """Apex Office Supplies Ltd
Invoice No: INV-3001
Invoice Date: 2026-11-12
Order ref 1007
Standing desk, walnut finish
2 pcs at $450.00 each
$900.00
Subtotal $900.00
Total Due $900.00"""

def run(fake_json):
    os.environ["LLM_PROVIDER"] = "fake"
    llm._call = lambda prompt: (json.dumps(fake_json), "fake")      # replace the network call
    llm.providers = lambda: ["fake"]
    lines = [l.strip() for l in TEXT.splitlines() if l.strip()]
    f = extract.extract(TEXT); f.pop("_lines"); items = f.pop("_items")
    assert items == [], "rules should not parse this layout"
    return llm.fill(TEXT, f, items, {"items", "po_number"})

good = {"po_number": "1007", "items": [{"description": "Standing desk, walnut finish", "qty": 2, "unit_price": 450, "amount": 900}]}
f, items, tr = run(good)
assert len(items) == 1 and items[0]["source"] == "llm" and f["po_number"]["value"] == "PO-1007", (items, f.get("po_number"))
print("PASS grounded LLM output accepted:", tr[0][2])

bad = {"po_number": "9999", "items": [{"description": "Standing desk, walnut finish", "qty": 2, "unit_price": 450, "amount": 900}, {"description": "Invented chair", "qty": 1, "unit_price": 100, "amount": 100}]}
f, items, tr = run(bad)
assert items == [] and "po_number" not in f, (items, f.get("po_number"))
print("PASS invented item and invented PO discarded:", tr[0][2])
