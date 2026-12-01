"""Regenerates the sample invoices in /samples (needs: pip install -r requirements-dev.txt).
The PDFs are already included, so you only need this if you want to change or add samples."""
import json
from pathlib import Path
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parent.parent / "samples"
ADDR = {"Apex Office Supplies Ltd": "12 Market Road, Leeds", "Apex Office Supply Ltd": "12 Market Road, Leeds", "Brightline Logistics Inc": "88 Harbor Ave, Rotterdam", "Sharma Stationers Pvt Ltd": "14 Karol Bagh, New Delhi",
        "Corvane IT Services": "5 Tech Park, Pune", "Delta Print Works": "41 Press Lane, Bristol"}

def items_block(items): return [("item", i) for i in items]
def table(vendor, no, date, po, items, sub, tax, total, due="2026-12-05", no_label="Invoice No", header=False, extra=(), title="INVOICE", dlabel="Invoice Date"):
    m = []
    if no: m.append(f"{no_label}: {no}")
    if date: m += [f"{dlabel}: {date}", f"Due Date: {due}"]
    if po: m.append(f"PO Number: {po}")
    m += list(extra)
    t = []
    if sub: t.append(f"Subtotal  ${sub}")
    if tax: t.append(tax)
    t.append(total)
    if header: items = [("Description", "Qty", "Unit price", "Amount")] + list(items)
    return {"vendor": vendor, "meta": m, "items": items, "totals": t, "free": [], "title": title}

def bundled(vendor, no, date, po, text, total):
    m = [f"Invoice No: {no}", f"Invoice Date: {date}"] + ([f"PO Number: {po}"] if po else [])
    return {"vendor": vendor, "meta": m, "items": [], "totals": [total], "free": text}

APEX_ITEMS = [("A4 paper 80gsm box", 40, "$25.00", "$1,000.00"), ("Ink cartridges", 30, "$60.00", "$1,800.00"), ("Ring binders", 100, "$12.00", "$1,200.00")]
S = [
 ("01_clean_apex.pdf", "Clean text PDF, explicit PO, exact match", None, "APPROVE", None, table("Apex Office Supplies Ltd", "INV-2041", "2026-11-02", "PO-1001", APEX_ITEMS, "4,000.00", "Tax (20%)  $800.00", "Total Due  $4,800.00")),
 ("02_split_brightline_1.pdf", "Split PO: invoice 1 of 2", "Split PO billing", "APPROVE", None, table("Brightline Logistics Inc", "BL-7781", "2026-11-03", "PO-1002", [("Freight services Nov part 1 of 2", 1, "$5,000.00", "$5,000.00")], "5,000.00", "Tax (0%)  $0.00", "Total Due  $5,000.00")),
 ("03_split_brightline_2.pdf", "Split PO: invoice 2 of 2 completes the PO", "Split PO billing", "APPROVE", None, table("Brightline Logistics Inc", "BL-7790", "2026-11-12", "PO-1002", [("Freight services Nov part 2 of 2", 1, "$7,000.00", "$7,000.00")], "7,000.00", "Tax (0%)  $0.00", "Total Due  $7,000.00")),
 ("04_overbill_brightline.pdf", "Split PO: extra invoice after PO is fully billed", "Split PO billing", "REVIEW", None, table("Brightline Logistics Inc", "BL-7802", "2026-11-15", "PO-1002", [("Additional handling surcharge", 1, "$1,500.00", "$1,500.00")], "1,500.00", "Tax (0%)  $0.00", "Total Due  $1,500.00")),
 ("05_no_po_corvane.pdf", "No PO reference, tax bundled: PO inferred", "Missing / implied PO", "APPROVE", None, bundled("Corvane IT Services", "CT-5502", "2026-11-05", None, ["Supply of laptop accessories and peripherals as agreed.", "Payment terms: net 30."], "Total (tax included)  $2,300.00")),
 ("06_ambiguous_delta.pdf", "No PO reference, two POs fit: ambiguous", "Missing / implied PO", "REVIEW", None, bundled("Delta Print Works", "DP-310", "2026-11-06", None, ["Printing services for November.", "Subtotal  $2,625.00", "Tax (20%)  $525.00"], "Total Due  $3,150.00")),
 ("07_duplicate_apex.pdf", "Same invoice re-sent as INV2041 (no hyphen)", "Duplicate, different formatting", "REJECT", None, table("Apex Office Supplies Ltd", "INV2041", "2026-11-09", "PO-1001", APEX_ITEMS, "4,000.00", "Tax (20%)  $800.00", "Total Due  $4,800.00")),
 ("08_scanned_corvane.pdf", "Scanned image, no text layer (needs OCR)", "Scanned / unreadable", "APPROVE", "REVIEW", "SCAN:" + json.dumps(table("Corvane IT Services", "CT-5530", "2026-11-08", "PO-1003", [("Annual software support", 1, "$8,000.00", "$8,000.00")], "8,000.00", "Tax (15%)  $1,200.00", "Total Due  $9,200.00"))),
 ("09_missing_fields_apex.pdf", "No invoice number and no date", "Missing critical fields", "REVIEW", None, {"vendor": "Apex Office Supplies Ltd", "meta": ["PO Number: PO-1001"], "items": [], "totals": ["Amount due  $1,200.00"], "free": ["Stationery top-up, as discussed."]}),
 ("10_lookalike_vendor.pdf", "Vendor name one letter off an approved vendor", "Lookalike vendor", "REVIEW", None, table("Apex Office Supply Ltd", "INV-9001", "2026-11-14", None, [("Printer toner", 10, "$215.00", "$2,150.00")], "2,150.00", "Tax (0%)  $0.00", "Total Due  $2,150.00")),
 ("11_math_error_delta.pdf", "Subtotal + tax does not equal total, and exceeds PO", "Arithmetic + over PO", "REVIEW", None, table("Delta Print Works", "DP-322", "2026-11-16", "PO-1005", [("Brochure print run", 1, "$3,000.00", "$3,000.00")], "3,000.00", "Tax (5%)  $150.00", "Total Due  $3,350.00")),
 ("12_multiline_items_apex.pdf", "Itemised, long descriptions wrapped over 2 lines (both wrap styles)", "Long / multi-line items", "APPROVE", None, table("Apex Office Supplies Ltd", "INV-2050", "2026-11-10", "PO-1007",
   [("Ergonomic office chair", 5, "$180.00", "$900.00"), "mesh back, adjustable lumbar support, black", "Height adjustable standing desk, 160cm,", ("walnut finish", 2, "$450.00", "$900.00")],
   "1,800.00", "Tax (20%)  $360.00", "Total Due  $2,160.00", header=True)),
 ("13_bundled_po_lookup_brightline.pdf", "Bundled lump sum, PO reference used to rebuild the breakdown", "Bundled invoice + PO lookup", "APPROVE", None, bundled("Brightline Logistics Inc", "BL-7815", "2026-11-17", "PO-1008", ["Warehousing and pallet handling, December, as per PO-1008."], "Total Due  $2,500.00")),
 ("15_gst_inr_sharma.pdf", "India: INR, CGST + SGST, GSTIN, lakh-style 1,18,000.00 numbers", "GST / INR / Indian number format", "APPROVE", None, table("Sharma Stationers Pvt Ltd", "SS/2026/0412", "2026-11-12", "PO-2001", [("Printer paper A4 80gsm", 1000, "100.00", "1,00,000.00")], "INR 1,00,000.00", "CGST (9%)  9,000.00\nSGST (9%)  9,000.00", "Total Due  INR 1,18,000.00", extra=["GSTIN: 07ABCDE1234F1Z5"])),
 ("16_not_received_apex.pdf", "Invoiced 10 monitors but only 6 received (3-way match)", "Goods receipt (3-way match)", "REVIEW", None, table("Apex Office Supplies Ltd", "INV-2080", "2026-11-14", "PO-1009", [("27 inch monitor", 10, "$200.00", "$2,000.00")], "2,000.00", "Tax (20%)  $400.00", "Total Due  $2,400.00")),
]

def lines_of(s):
    L = [(s["vendor"], 16), (ADDR.get(s["vendor"], ""), 9), ("", 9), (s.get("title", "INVOICE"), 14), ("", 9)] + [(m, 10) for m in s["meta"]] + [("", 9)]
    for i in s["items"]: L.append((i, 10))
    L += [("", 9)] + [(x, 10) for t in s["free"] + s["totals"] for x in t.split("\n")]
    return L

def text_pdf(path, s):
    c = canvas.Canvas(str(path), pagesize=A4); y = 800
    for it, size in lines_of(s):
        if isinstance(it, (tuple, list)):
            for x, v in zip((50, 330, 400, 480), it): c.setFont("Helvetica", size); c.drawString(x, y, str(v))
        else: c.setFont("Helvetica-Bold" if size > 12 else "Helvetica", size); c.drawString(50, y, it)
        y -= size + 7
    c.save()

def scan_pdf(path, s):
    img = Image.new("RGB", (1240, 1754), "white"); d = ImageDraw.Draw(img)
    f = lambda n: ImageFont.load_default(size=n)
    y = 120
    for it, size in lines_of(s):
        sz = int(size * 3.2)
        if isinstance(it, (tuple, list)):
            for x, v in zip((100, 700, 880, 1030), it): d.text((x, y), str(v), fill=(20, 20, 20), font=f(sz))
        else: d.text((100, y), it, fill=(20, 20, 20), font=f(sz))
        y += sz + 22
    img.rotate(0.4, fillcolor="white").save(path, "PDF", resolution=150)

if __name__ == "__main__":
    OUT.mkdir(exist_ok=True); man = []
    for fn, label, edge, exp, exp_no_ocr, spec in S:
        if isinstance(spec, str) and spec.startswith("SCAN:"): scan_pdf(OUT / fn, json.loads(spec[5:]))
        else: text_pdf(OUT / fn, spec)
        man.append({"file": fn, "label": label, "edge_case": edge, "expect": exp, "expect_without_ocr": exp_no_ocr or exp})
    (OUT / "manifest.json").write_text(json.dumps({"as_of": "2026-11-20", "samples": man}, indent=1))
    print("wrote", len(man), "samples")
