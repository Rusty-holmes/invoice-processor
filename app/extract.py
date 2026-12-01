"""Stage 1-2: get text out of the PDF, then pull structured fields out of the text using plain rules.
Every field comes back as {value, source, conf, evidence} so the UI can show where it came from."""
import io, re
from datetime import datetime
from pypdf import PdfReader

MONEY = re.compile(r"(?<![\d.,])((?:\d{1,2}(?:,\d{2})+,\d{3}|\d{1,3}(?:,\d{3})+|\d+)\.\d{2})(?!\d)")   # also Indian grouping 1,18,000.00
DATE = re.compile(r"(\d{4}-\d{2}-\d{2}|\d{1,2}[/.]\d{1,2}[/.]\d{4}|\d{1,2}\s+[A-Za-z]{3,9}\.?,?\s+\d{4}|[A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4})")
FMTS = ["%Y-%m-%d", "%d/%m/%Y", "%d.%m.%Y", "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%B %d %Y"]  # DD/MM assumed, not MM/DD
GENERIC = {"invoice", "tax invoice", "bill", "statement", "receipt", "page 1", "original"}

def read_text(data: bytes):
    r = PdfReader(io.BytesIO(data))
    def page_text(p):
        try: return p.extract_text(extraction_mode="layout") or ""   # keeps table rows on one line
        except Exception: return p.extract_text() or ""
    return "\n".join(page_text(p) for p in r.pages), len(r.pages)

def parse_date(s):
    s = re.sub(r"\s+", " ", s.strip().replace(".,", ","))
    s = re.sub(r"\bSept\.?(?=\s|,|$)", "Sep", s, flags=re.I)
    for f in FMTS:
        try: return datetime.strptime(s, f).date().isoformat()
        except ValueError: pass
    return None

def money(line):
    m = MONEY.findall(line)
    return float(m[-1].replace(",", "")) if m else None

def F(value, conf, evidence): return {"value": value, "source": "rules", "conf": conf, "evidence": evidence}

def extract(text: str) -> dict:
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    out = {}
    # invoice number
    for pat in (r"(?i)\b(?:invoice|inv|credit\s*note|credit\s*memo)\s*(?:no\.?|number|num|#)\s*[:#.\-]?\s*([A-Z0-9][A-Z0-9\-/_]{2,})", r"(?i)\binvoice\s*[:#]\s*([A-Z0-9][A-Z0-9\-/_]{2,})"):
        for m in re.finditer(pat, text):
            if re.search(r"\d", m.group(1)): out["invoice_number"] = F(m.group(1).upper(), .9, m.group(0)); break
        if "invoice_number" in out: break
    # dates (label on the line, or on the next line)
    def find_date(labels, forbid=()):
        for i, l in enumerate(lines):
            ll = l.lower()
            if any(k in ll for k in labels) and not any(k in ll for k in forbid):
                for cand in (l, lines[i + 1] if i + 1 < len(lines) else ""):
                    m = DATE.search(cand)
                    if m and parse_date(m.group(1)): return F(parse_date(m.group(1)), .9, l)
    d = find_date(["invoice date", "date of issue", "issue date", "date:"], forbid=["due"]) or find_date(["date"], forbid=["due", "update"])
    if d: out["invoice_date"] = d
    dd = find_date(["due date", "payment due", "due:"])
    if dd: out["due_date"] = dd
    # PO reference (explicit)
    m = re.search(r"\bPO[-\s]?(\d{3,})\b", text) or re.search(r"(?i)purchase\s*order\s*(?:no\.?|number|ref\w*|#)?\s*[:#]?\s*(?:PO[-\s]?)?(\d{3,})", text)
    if m: out["po_number"] = F("PO-" + m.group(1), .9, m.group(0))
    # money lines: subtotal / tax / total (priority order, last match wins)
    def line_money(test):
        hit = None
        for l in lines:
            if test(l.lower()) and money(l) is not None: hit = (money(l), l)
        return hit
    sub = line_money(lambda s: re.search(r"sub[\s-]?total", s))
    tl = [(money(l), l) for l in lines if re.search(r"\b(tax|vat|gst|cgst|sgst|igst)\b", l.lower()) and not re.search(r"incl|^\s*sub", l.lower()) and money(l) is not None]
    whole = [t for t in tl if re.match(r"(?i)\s*total\s+(tax|gst|vat)", t[1])]
    parts = [t for t in tl if not re.match(r"(?i)\s*total", t[1])]
    pick = whole[-1:] or parts
    tax = (round(sum(t[0] for t in pick), 2), " + ".join(t[1].strip() for t in pick)) if pick else None
    tot = None
    for test in (lambda s: "grand total" in s, lambda s: re.search(r"total (due|payable)|amount (due|payable)|balance due", s),
                 lambda s: "total" in s and not re.search(r"sub[\s-]?total", s)):
        tot = line_money(test)
        if tot: break
    for k, v in (("subtotal", sub), ("tax", tax), ("total", tot)):
        if v: out[k] = F(v[0], .9, v[1])
    # currency
    cur = {"$": "USD", "₹": "INR", "€": "EUR", "£": "GBP"}
    m = re.search(r"\b(USD|INR|EUR|GBP)\b", text) or re.search(r"([$₹€£])", text) or re.search(r"\b(Rs)\.?\s?\d", text)
    if m: out["currency"] = F(cur.get(m.group(1), "INR" if m.group(1) == "Rs" else m.group(1)), .8, m.group(0))
    m = re.search(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b", text)
    if m: out["gstin"] = F(m.group(0), .9, m.group(0))
    # tax embedded in total: derive subtotal when only tax + total are present
    if "tax" in out and "total" in out and "subtotal" not in out:
        out["subtotal"] = {**F(round(out["total"]["value"] - out["tax"]["value"], 2), .6, "derived: total - tax"), "source": "derived"}
    out["_items"] = parse_items(lines)
    out["_lines"] = lines
    return out

NUM = r"(?:\d{1,2}(?:,\d{2})+,\d{3}|\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?"
TAIL = re.compile(rf"((?:\s+[$€£₹]?\s?{NUM}){{1,3}})\s*$")
HEAD = re.compile(r"(?i)\b(description|item|particulars|details)\b.*\b(amount|total|qty|quantity|price|rate)\b")
TOT_START = re.compile(r"(?i)\s*(sub[\s-]?total|grand total|total|amount (due|payable)|balance due|tax(?!\s+(?:invoice|no\.?|number|id)\b)|vat|gst)\b")
_n = lambda s: float(s.replace(",", ""))

def split_row(line):
    """'desc  [qty]  [unit]  amount' -> (desc, qty, unit, amount) or None."""
    m = TAIL.search(line)
    if not m: return None
    desc = line[:m.start()].strip(" .:-|")
    if len(re.findall(r"[A-Za-z]", desc)) < 3: return None
    t = re.findall(NUM, m.group(1))
    if len(t) == 3: q, u, a = map(_n, t)
    elif len(t) == 2:
        if "." in t[0]: q, u, a = 1.0, _n(t[0]), _n(t[1])
        else: q, a = _n(t[0]), _n(t[1]); u = a / q if q else a
    else:
        if "." not in t[0]: return None          # a lone integer is not an amount ("net 30", "Nov 2026")
        q, a = 1.0, _n(t[0]); u = a
    return desc, q, round(u, 2), round(a, 2)

def item_zone(lines):
    te = next((i for i, l in enumerate(lines) if TOT_START.match(l)), len(lines))
    hs = next((i for i, l in enumerate(lines[:te]) if HEAD.search(l)), None)
    if hs is not None: return hs + 1, te, True
    meta = [i for i, l in enumerate(lines[:te]) if re.match(r"^[A-Za-z][\w .#/&-]{1,30}:\s*\S", l) or l.strip().lower() in ("invoice", "tax invoice")]
    return (meta[-1] + 1 if meta else 0), te, False

def looks_itemised(lines):
    zs, te, head = item_zone(lines)
    return head or any(MONEY.search(l) for l in lines[zs:te])

def parse_items(lines):
    """Handles descriptions wrapped over several lines: text above the numbers (prefix) or below them (starts lowercase)."""
    zs, te, _ = item_zone(lines); items, buf = [], []
    for l in lines[zs:te]:
        r = split_row(l)
        if r:
            d, q, u, a = r
            items.append({"description": re.sub(r"\s+", " ", " ".join(buf + [d])).strip(), "qty": q, "unit_price": u, "amount": a, "source": "rules",
                          "wrapped": bool(buf), "calc_ok": abs(q * u - a) <= max(0.02, 0.01 * a)}); buf = []
        else:
            t = l.strip()
            if re.match(r"^[a-z(]", t) and items and not buf: items[-1]["description"] += " " + t; items[-1]["wrapped"] = True
            else: buf.append(t)
    return items

def guess_vendor(lines, vendors, ratio_min):
    """Return (raw_name, matched_vendor or None, kind, ratio). Exact name/alias anywhere beats fuzzy match on the top lines."""
    import difflib
    low = "\n".join(lines).lower()
    names = [(n, v) for v in vendors for n in [v["name"]] + v.get("aliases", [])]
    for n, v in names:
        if n.lower() in low: return n, v, "exact", 1.0
    norm = lambda s: re.sub(r"[^a-z0-9 ]", "", s.lower()).strip()
    best = (0, None, None)
    for l in lines[:8]:
        for n, v in names:
            r = difflib.SequenceMatcher(None, norm(l), norm(n)).ratio()
            if r > best[0]: best = (r, l, v)
    if best[0] >= ratio_min: return best[1], best[2], "lookalike", round(best[0], 2)
    raw = next((l for l in lines[:6] if l.lower() not in GENERIC and not re.match(r"(?i)invoice", l)), lines[0] if lines else "")
    return raw, None, "unknown", round(best[0], 2)
