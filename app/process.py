"""The whole pipeline: PDF bytes in, decision out. Each stage writes to `trace` so nothing is hidden."""
import hashlib, time
from datetime import date
from . import extract, ocr, llm, rules, ledger

REQUIRED = ("invoice_number", "invoice_date", "total")

class Trace(list):
    """Trace list that publishes each appended stage as soon as the pipeline reaches it."""
    def __init__(self, on_event=None):
        super().__init__(); self.on_event = on_event
    def append(self, event):
        super().append(event)
        if self.on_event: self.on_event({"type": "stage", **event})

def _early(decision, headline, reasons, trace, filename, h):
    r = {"decision": decision, "headline": headline, "reasons": reasons, "trace": trace, "fields": {}, "items": [], "po_number": None, "po_match": "none", "balance": None,
         "vendor_id": None, "vendor_name": None, "invoice_key": None, "filename": filename}
    r["id"] = ledger.save(r, filename, h); return r

def process(data: bytes, filename: str = "invoice.pdf", as_of: str | None = None, on_event=None):
    ledger.init(); cfg = ledger.config()
    as_of_d = date.fromisoformat(as_of) if as_of else date.today()
    trace = Trace(on_event); T = lambda s, st, d: trace.append({"step": s, "status": st, "detail": d})
    h = hashlib.sha256(data).hexdigest()
    T("Ingest", "info", f"{filename}, {max(1, len(data) // 1024)} KB, as-of date {as_of_d}")
    if not data[:5] == b"%PDF-":
        T("Ingest", "fail", "Not a PDF file"); return _early("REVIEW", "Not a readable PDF.", [{"sev": "review", "text": "File is not a valid PDF."}], trace, filename, h)
    try: text, pages = extract.read_text(data)
    except Exception as e:
        T("Ingest", "fail", f"PDF could not be opened ({type(e).__name__})"); return _early("REVIEW", "PDF is corrupt or encrypted.", [{"sev": "review", "text": "PDF could not be opened (corrupt or password protected)."}], trace, filename, h)
    ocr_used = False
    if len(text.strip()) < 40:
        T("Text layer", "warn", f"{pages} page(s) with no machine-readable text: looks like a scan")
        t2, reason, eng = ocr.run(data)
        if t2 and len(t2.strip()) >= 40: text, ocr_used = t2, True; T("OCR", "pass", f"Read {len(t2.splitlines())} lines with {eng} OCR. OCR text can contain errors, so values are marked lower confidence")
        else:
            T("OCR", "fail", reason or "OCR found no text")
            return _early("REVIEW", "Scanned invoice that could not be read automatically.", [{"sev": "review", "text": f"Scanned PDF with no text layer. {reason or 'OCR found no text.'} Process manually or install OCR."}], trace, filename, h)
    else: T("Text layer", "pass", f"{pages} page(s), {len(text)} characters of machine-readable text")

    return analyse(text, h, filename, as_of_d, cfg, trace, ocr_used, pages)

def analyse(text, h, filename, as_of_d, cfg, trace, ocr_used=False, pages=1, overrides=None, exclude_id=None, actor="system"):
    t0 = time.time(); T = lambda s, st, d: trace.append({"step": s, "status": st, "detail": d})
    fields = extract.extract(text)
    lines, items = fields.pop("_lines"), fields.pop("_items")
    if ocr_used:
        for f in fields.values(): f["conf"] = round(f["conf"] * 0.8, 2); f["source"] = "ocr+rules"
    T("Extraction", "pass", "Found: " + ", ".join(k for k in fields) + (f"; {len(items)} line item(s)" + (f", {sum(1 for i in items if i.get('wrapped'))} with wrapped descriptions" if any(i.get('wrapped') for i in items) else "") if items else ""))
    # Fallback ladder: rules first. Ask the LLM only for what rules could not find, and only accept what can be verified in the text.
    need = {k for k in REQUIRED if k not in fields}
    if "po_number" not in fields: need.add("po_number")
    sub = (fields.get("subtotal") or {}).get("value")
    if not items and extract.looks_itemised(lines): need.add("items")
    elif items and sub is not None and abs(sum(i["amount"] for i in items) - sub) > 0.02: need.add("items"); T("Item table", "warn", "Parsed lines do not add up to the subtotal; asking for a second reading")
    elif not items: T("Item table", "info", "No item table found: treating as a bundled invoice and using the PO to explain it")
    if overrides:   # a person corrected fields: trust them, do not call the LLM
        for k, v in overrides.items():
            if v not in (None, ""): fields[k] = {"value": v, "source": "human", "conf": 1.0, "evidence": f"corrected by {actor}"}
        need = set(); T("Correction", "info", "Re-running every check with: " + ", ".join(f"{k}={v}" for k, v in overrides.items() if v not in (None, "")))
    if need and (llm.providers() or need & set(REQUIRED)):
        fields, items, lt = llm.fill(text, fields, items, need)
        for s_, st, d in lt: T(s_, st, d)

    res = rules.evaluate(fields, lines, items, h, as_of_d, cfg, trace, exclude_id)
    # Only ask for a second opinion when a REVIEW could plausibly come from a misread
    # invoice value. Vendor identity and duplicate warnings remain procurement checks.
    recoverable = {"Completeness", "Arithmetic", "Line items", "Line arithmetic", "Tax rate", "Date", "Amount vs PO", "Currency", "PO match", "Line items vs PO", "Goods receipt", "Approval limit"}
    recoverable_review = any(t.get("step") in recoverable and t.get("status") == "fail" for t in trace)
    procurement_conflict = any((t.get("step") == "Vendor" and t.get("status") == "fail") or
                               (t.get("step") == "Duplicate" and t.get("status") == "warn") for t in trace)
    if res["decision"] == "REVIEW":
        if overrides:
            T("LLM review", "info", "Second reading skipped: a person supplied corrections; the full rules were re-run with those values.")
        elif procurement_conflict:
            T("LLM review", "info", "Second reading skipped: vendor identity or duplicate checks need procurement review and are not decided by an LLM.")
        elif recoverable_review:
            status, detail = llm.review_extraction(text, fields, items, trace)
            T("LLM review", status, detail)
        else:
            T("LLM review", "info", "Second reading skipped: this REVIEW has no extraction-related failed check for the LLM to verify; the rules decision stands.")
    T("Decision", {"APPROVE": "pass", "REVIEW": "warn", "REJECT": "fail"}[res["decision"]], f"{res['decision']}: {res['headline']}")
    res.update(trace=trace, fields=fields, items=items, filename=filename, text=text[:30000], as_of=as_of_d.isoformat(), ms=round((time.time() - t0) * 1000))
    if exclude_id: ledger.update(exclude_id, res); ledger.audit("corrected", exclude_id, f"now {res['decision']}"); res["id"] = exclude_id
    else: res["id"] = ledger.save(res, filename, h)
    return res

def reprocess(inv_id, overrides, as_of=None, on_event=None):
    """Re-run all checks on a stored invoice after a person fixes fields (the human-in-the-loop path)."""
    ledger.init(); rec = ledger.get(inv_id)
    if not rec: raise KeyError(inv_id)
    old = __import__("json").loads(rec["result"]); trace = Trace(on_event); trace.append({"step": "Ingest", "status": "info", "detail": f"Re-check of {rec['filename']} using stored text"})
    return analyse(old["text"], rec["file_hash"], rec["filename"], date.fromisoformat(as_of or old.get('as_of') or date.today().isoformat()), ledger.config(), trace, overrides=overrides, exclude_id=inv_id, actor=ledger.user()["name"])
