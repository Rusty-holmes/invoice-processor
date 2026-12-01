"""Runs every sample through the pipeline and checks the decision. Run:  python -m tests.test_samples"""
import json, sys
from pathlib import Path
from app import ledger, ocr
from app.process import process

ROOT = Path(__file__).resolve().parent.parent
m = json.loads((ROOT / "samples" / "manifest.json").read_text())
ledger.init(); ledger.reset(); bad = 0
for s in m["samples"]:
    r = process((ROOT / "samples" / s["file"]).read_bytes(), s["file"], m["as_of"])
    want = s["expect"] if ocr.available() else s["expect_without_ocr"]
    ok = r["decision"] == want; bad += not ok
    print(("PASS" if ok else "FAIL"), s["file"].ljust(28), r["decision"].ljust(7), "(want %s)" % want, "|", r["headline"][:95])
print("\nOCR:", "on" if ocr.available() else "off", "|", "ALL PASSED" if not bad else f"{bad} FAILED")
sys.exit(1 if bad else 0)
