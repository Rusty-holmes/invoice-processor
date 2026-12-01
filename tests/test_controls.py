"""Checks the controls a company relies on: human corrections re-run the rules, and the audit trail detects tampering.  python -m tests.test_controls"""
import json, sqlite3
from pathlib import Path
from app import ledger
from app.process import process, reprocess

R = Path(__file__).resolve().parent.parent; m = json.loads((R / "samples" / "manifest.json").read_text())
ledger.init(); ledger.reset()
run = lambda f: process((R / "samples" / f).read_bytes(), f, m["as_of"])
amb = run("06_ambiguous_delta.pdf"); assert amb["decision"] == "REVIEW"
fixed = reprocess(amb["id"], {"po_number": "PO-1005"}); assert fixed["decision"] == "APPROVE" and fixed["id"] == amb["id"] and fixed["fields"]["po_number"]["source"] == "human"
print("PASS correcting the PO re-runs every rule and approves; the edit is marked 'human'")
dup = run("01_clean_apex.pdf"); again = reprocess(dup["id"], {})
assert again["decision"] == "APPROVE", again["headline"]; print("PASS re-checking a record does not flag it as a duplicate of itself")
assert ledger.audit_log()["intact"]; print("PASS audit chain intact:", len(ledger.audit_log()["entries"]), "entries")
c = sqlite3.connect(ledger.DB); c.execute("UPDATE audit SET detail='edited later' WHERE id=2"); c.commit()
assert not ledger.audit_log()["intact"]; print("PASS editing a past audit entry is detected")
ledger.reset()
