"""Every approved sample must come out complete and in the configured format. Run:  python -m tests.test_output"""
import json
from pathlib import Path
from app import ledger, output
from app.process import process
ROOT = Path(__file__).resolve().parent.parent; m = json.loads((ROOT / "samples" / "manifest.json").read_text()); ledger.init(); ledger.reset(); bad = 0; recs = {}
for s in m["samples"]:
    r = process((ROOT / "samples" / s["file"]).read_bytes(), s["file"], m["as_of"]); recs[s["file"][:2]] = (r, output.build(r))
for k, (r, o) in recs.items():
    want = r["decision"] == "APPROVE"; ok = o["ready"] == want; bad += not ok
    print("PASS" if ok else "FAIL", k, "ready" if o["ready"] else "not ready", "|", (o["problems"] or ["complete"])[0][:80])
o = recs["12"][1]; assert len(o["lines"]) == 2 and o["lines"][0]["description"].startswith("Ergonomic office chair mesh back"), o["lines"][0]
o = recs["15"][1]; assert o["header"]["currency"] == "INR" and o["header"]["total"] == 118000.0 and o["lines"][0]["line_amount"] == 100000.0, o["header"]
o = recs["13"][1]; assert [l["line_source"] for l in o["lines"]] == ["po_breakdown"] * 2 and sum(l["line_amount"] for l in o["lines"]) == 2500.0
csv_text = output.to_csv([x[1] for x in recs.values() if x[1]["ready"]]); assert csv_text.splitlines()[0].startswith("vendor_id,vendor_name,invoice_number")
print("\nCSV rows:", len(csv_text.splitlines()) - 1, "|", "ALL PASSED" if not bad else f"{bad} FAILED"); raise SystemExit(bad)
