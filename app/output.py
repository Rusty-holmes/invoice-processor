"""Turns a processed invoice into YOUR format. The format is data, not code: edit data/output_format.json
(column names, which field feeds each column, date format, decimals, which columns are required)."""
import csv, io, json
from datetime import datetime
from pathlib import Path

FMT = Path(__file__).resolve().parent.parent / "data" / "output_format.json"
def load_format(): return json.loads(FMT.read_text())

def _get(res, src, line=None, n=0):
    if line is not None: return n if src == "#" else line.get(src)
    if src.startswith("fields."): return (res.get("fields", {}).get(src[7:]) or {}).get("value")
    return res.get(src)

def _fmt(v, typ, f, problems, col):
    if v in (None, ""): return None
    try:
        if typ == "date": return datetime.strptime(str(v)[:10], "%Y-%m-%d").strftime(f["date_format"])
        if typ == "money": return round(float(v), f["decimals"])
        if typ == "number": return float(v) if float(v) != int(float(v)) else int(float(v))
    except Exception: problems.append(f"{col}: '{v}' is not a valid {typ}"); return None
    return v

def build(res, final_decision=None):
    """-> {format, ready, problems, header{}, lines[]}. ready = approved AND every required column is filled."""
    f = load_format(); problems = []; final = final_decision or res.get("decision")
    head = {}
    for c in f["header"]:
        v = _fmt(_get(res, c["from"]), c.get("type"), f, problems, c["column"])
        if v is None and c.get("default") is not None and c["column"] != "po_number": v = c["default"]
        if v is None and c.get("required"): problems.append(f"{c['column']} is missing")
        head[c["column"]] = v
    items = res.get("items") or []
    if items: src = items
    elif res.get("breakdown"): src = [{"description": b["description"], "amount": b["amount"], "qty": None, "unit_price": None, "source": "po_breakdown"} for b in res["breakdown"]]
    else:
        amt = (res.get("fields", {}).get("subtotal") or res.get("fields", {}).get("total") or {}).get("value")
        src = [{"description": "(no item detail on invoice)", "amount": amt, "qty": None, "unit_price": None, "source": "summary"}] if amt is not None else []
    lines = [{c["column"]: _fmt(_get(res, c["from"], it, n), c.get("type"), f, problems, c["column"]) for c in f["line"]} for n, it in enumerate(src, 1)]
    if final != "APPROVE": problems.append(f"not approved: {res.get('headline', final)}")
    return {"format": f["name"], "ready": not problems, "status": final, "problems": problems, "header": head, "lines": lines}

def to_rows(rec):
    """One CSV row per line item with the invoice header repeated (the usual AP import shape)."""
    return [{**rec["header"], **ln} for ln in (rec["lines"] or [{}])]

def to_csv(recs):
    rows = [r for rec in recs for r in to_rows(rec)]; f = load_format(); cols = [c["column"] for c in f["header"]] + [c["column"] for c in f["line"]]
    buf = io.StringIO(); w = csv.DictWriter(buf, fieldnames=cols); w.writeheader(); w.writerows(rows); return buf.getvalue()
