"""SQLite ledger: every processed invoice, plus how much of each PO has been billed. Stdlib only."""
import contextvars, csv, hashlib, json, sqlite3, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DB = DATA / "ledger.db"
_db = contextvars.ContextVar("db", default=None)
_user = contextvars.ContextVar("user", default={"name": "demo", "role": "admin", "limit": None, "auth": False})
def set_user(u): _user.set(u)
def user(): return _user.get()   # which database this request uses

def use_session(sid):
    """Each visitor gets their own ledger file, so strangers on a public link cannot see or disturb each other's demo."""
    d = DATA / "sessions"; d.mkdir(exist_ok=True); _db.set(d / f"{sid}.db")

def cleanup_sessions(max_age_s=3 * 86400):
    d = DATA / "sessions"
    if d.exists():
        for f in d.glob("*.db"):
            if time.time() - f.stat().st_mtime > max_age_s: f.unlink(missing_ok=True)

def conn():
    c = sqlite3.connect(_db.get() or DB, timeout=20); c.row_factory = sqlite3.Row; return c

def init():
    with conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS invoices(
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, filename TEXT, file_hash TEXT,
            vendor_id TEXT, vendor_name TEXT, invoice_no TEXT, invoice_key TEXT, inv_date TEXT,
            total REAL, currency TEXT, po_number TEXT, po_match TEXT,
            decision TEXT, final_decision TEXT, note TEXT, result TEXT, actor TEXT)""")
        c.execute("""CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, actor TEXT, action TEXT, invoice_id INTEGER, detail TEXT, prev TEXT, hash TEXT)""")
        c.execute("""CREATE TABLE IF NOT EXISTS uploaded_vendors(id TEXT PRIMARY KEY, name TEXT NOT NULL, aliases TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL, tax_rate REAL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS uploaded_pos(po_number TEXT PRIMARY KEY, vendor_id TEXT NOT NULL, description TEXT NOT NULL, amount REAL NOT NULL, currency TEXT NOT NULL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS uploaded_po_lines(po_number TEXT NOT NULL, line_no INTEGER NOT NULL, description TEXT NOT NULL, qty REAL NOT NULL, unit_price REAL NOT NULL, amount REAL NOT NULL, received_qty REAL, PRIMARY KEY(po_number,line_no))""")

def uploaded_procurement():
    with conn() as c:
        return c.execute("SELECT COUNT(*) FROM uploaded_pos").fetchone()[0] > 0

def replace_procurement(vendors_, pos_, lines_):
    """Replace only the active ledger's procurement data (session DB in public demo mode)."""
    with conn() as c:
        c.execute("DELETE FROM uploaded_po_lines"); c.execute("DELETE FROM uploaded_pos"); c.execute("DELETE FROM uploaded_vendors")
        c.executemany("INSERT INTO uploaded_vendors(id,name,aliases,status,tax_rate) VALUES(?,?,?,?,?)",
                      [(v["id"], v["name"], json.dumps(v.get("aliases", [])), v["status"], v.get("tax_rate")) for v in vendors_])
        c.executemany("INSERT INTO uploaded_pos(po_number,vendor_id,description,amount,currency) VALUES(?,?,?,?,?)",
                      [(p["po_number"], p["vendor_id"], p["description"], p["amount"], p["currency"]) for p in pos_])
        c.executemany("INSERT INTO uploaded_po_lines(po_number,line_no,description,qty,unit_price,amount,received_qty) VALUES(?,?,?,?,?,?,?)",
                      [(x["po_number"], x["line_no"], x["description"], x["qty"], x["unit_price"], x["amount"], x.get("received_qty")) for x in lines_])

def vendors():
    if uploaded_procurement():
        with conn() as c: rows = c.execute("SELECT * FROM uploaded_vendors ORDER BY name").fetchall()
        return [{"id": r["id"], "name": r["name"], "aliases": json.loads(r["aliases"]), "status": r["status"], "tax_rate": r["tax_rate"]} for r in rows]
    return json.loads((DATA / "vendors.json").read_text())
def config(): return json.loads((DATA / "config.json").read_text())
def pos():
    if uploaded_procurement():
        with conn() as c: rows = c.execute("SELECT * FROM uploaded_pos ORDER BY po_number").fetchall()
        return {r["po_number"]: {**dict(r), "amount": float(r["amount"])} for r in rows}
    with open(DATA / "purchase_orders.csv") as f:
        return {r["po_number"]: {**r, "amount": float(r["amount"])} for r in csv.DictReader(f)}

def po_lines(po):
    if uploaded_procurement():
        with conn() as c: rows = c.execute("SELECT * FROM uploaded_po_lines WHERE po_number=? ORDER BY line_no", (po,)).fetchall()
        return [{"line_no": r["line_no"], "description": r["description"], "qty": r["qty"], "unit_price": r["unit_price"], "amount": r["amount"]} for r in rows]
    with open(DATA / "purchase_order_lines.csv") as f:
        return [{"line_no": int(r["line_no"]), "description": r["description"], "qty": float(r["qty"]), "unit_price": float(r["unit_price"]), "amount": float(r["amount"])}
                for r in csv.DictReader(f) if r["po_number"] == po]

def billed(po, exclude_id=None):
    with conn() as c:
        r = c.execute("SELECT COALESCE(SUM(total),0) s FROM invoices WHERE po_number=? AND final_decision='APPROVE' AND id != ?", (po, exclude_id or -1)).fetchone()
    return round(r["s"], 2)

def pending_billed(po, exclude_id=None):
    """PO exposure awaiting a human decision; reserve it to avoid double-committing the balance."""
    with conn() as c:
        r = c.execute("SELECT COALESCE(SUM(total),0) s FROM invoices WHERE po_number=? AND final_decision='REVIEW' AND id != ?", (po, exclude_id or -1)).fetchone()
    return round(r["s"], 2)

def po_table():
    vmap = {v["id"]: v["name"] for v in vendors()}
    out = []
    for p in pos().values():
        b, pending = billed(p["po_number"]), pending_billed(p["po_number"])
        out.append({**p, "vendor": vmap.get(p["vendor_id"]), "billed": b, "pending_review": pending, "remaining": round(p["amount"] - b - pending, 2)})
    return out

def prior(vendor_id, exclude_id=None):
    with conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM invoices WHERE vendor_id=? AND final_decision IN ('APPROVE','REVIEW') AND id != ?", (vendor_id, exclude_id or -1))]

def file_seen(h, exclude_id=None):
    with conn() as c:
        return c.execute("SELECT id FROM invoices WHERE file_hash=? AND final_decision IN ('APPROVE','REVIEW') AND id != ?", (h, exclude_id or -1)).fetchone()

def save(r, filename, file_hash):
    f = r.get("fields", {}); g = lambda k: (f.get(k) or {}).get("value")
    with conn() as c:
        cur = c.execute("""INSERT INTO invoices(ts,filename,file_hash,vendor_id,vendor_name,invoice_no,invoice_key,inv_date,total,currency,po_number,po_match,decision,final_decision,result,actor)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (time.time(), filename, file_hash, r.get("vendor_id"), r.get("vendor_name"), g("invoice_number"), r.get("invoice_key"),
             g("invoice_date"), g("total"), g("currency"), r.get("po_number"), r.get("po_match"), r["decision"], r["decision"], json.dumps(r), user()["name"]))
        i = cur.lastrowid
    audit("processed", i, f"{filename} -> {r['decision']}")
    return i

def history():
    with conn() as c:
        rows = c.execute("SELECT id,ts,filename,vendor_name,invoice_no,inv_date,total,currency,po_number,po_match,decision,final_decision,note FROM invoices ORDER BY id DESC").fetchall()
    return [dict(r) for r in rows]

def get(i):
    with conn() as c:
        r = c.execute("SELECT * FROM invoices WHERE id=?", (i,)).fetchone()
    return dict(r) if r else None

def receipts(po):
    if uploaded_procurement():
        with conn() as c: rows = c.execute("SELECT line_no,received_qty FROM uploaded_po_lines WHERE po_number=? AND received_qty IS NOT NULL", (po,)).fetchall()
        return {int(r["line_no"]): float(r["received_qty"]) for r in rows}
    p = DATA / "goods_receipts.csv"
    if not p.exists(): return {}
    with open(p) as f: return {int(r["line_no"]): float(r["received_qty"]) for r in csv.DictReader(f) if r["po_number"] == po}

def update(i, res):
    with conn() as c:
        g = lambda k: (res["fields"].get(k) or {}).get("value")
        c.execute("UPDATE invoices SET vendor_id=?,vendor_name=?,invoice_no=?,invoice_key=?,inv_date=?,total=?,currency=?,po_number=?,po_match=?,decision=?,final_decision=?,result=? WHERE id=?",
                  (res.get("vendor_id"), res.get("vendor_name"), g("invoice_number"), res.get("invoice_key"), g("invoice_date"), g("total"), g("currency"), res.get("po_number"), res.get("po_match"), res["decision"], res["decision"], json.dumps(res), i))

def audit(action, invoice_id=None, detail=""):
    """Append-only, hash-chained: each row's hash covers the previous row, so editing history breaks the chain."""
    with conn() as c:
        row = c.execute("SELECT hash FROM audit ORDER BY id DESC LIMIT 1").fetchone(); prev = row[0] if row else ""
        ts, a = time.time(), user()["name"]
        h = hashlib.sha256(json.dumps([prev, ts, a, action, invoice_id, detail]).encode()).hexdigest()
        c.execute("INSERT INTO audit(ts,actor,action,invoice_id,detail,prev,hash) VALUES(?,?,?,?,?,?,?)", (ts, a, action, invoice_id, detail, prev, h))

def audit_log(verify=True):
    with conn() as c: rows = [dict(r) for r in c.execute("SELECT * FROM audit ORDER BY id")]
    ok, prev = True, ""
    for r in rows:
        if r["prev"] != prev or r["hash"] != hashlib.sha256(json.dumps([r["prev"], r["ts"], r["actor"], r["action"], r["invoice_id"], r["detail"]]).encode()).hexdigest(): ok = False
        prev = r["hash"]
    return {"intact": ok, "entries": rows[::-1][:200]}

def analytics():
    with conn() as c: rows = c.execute("SELECT decision, final_decision, total, result FROM invoices").fetchall()
    n = len(rows); auto = sum(r["decision"] == "APPROVE" for r in rows); issues = {}; ms = []
    for r in rows:
        res = json.loads(r["result"]); ms.append(res.get("ms", 0))
        for t in res.get("trace", []):
            if t["status"] == "fail" and t["step"] != "Decision": issues[t["step"]] = issues.get(t["step"], 0) + 1
    return {"processed": n, "auto_approved": auto, "stp_rate": round(100 * auto / n, 1) if n else 0, "needs_review": sum(r["final_decision"] == "REVIEW" for r in rows),
            "rejected": sum(r["final_decision"] == "REJECT" for r in rows), "human_resolved": sum(r["decision"] == "REVIEW" and r["final_decision"] != "REVIEW" for r in rows),
            "value_approved": round(sum((r["total"] or 0) for r in rows if r["final_decision"] == "APPROVE"), 2), "avg_ms": round(sum(ms) / len(ms)) if ms else 0,
            "top_issues": sorted(issues.items(), key=lambda x: -x[1])[:6]}

def resolve(i, action, note):
    final = {"approve": "APPROVE", "reject": "REJECT"}[action]
    with conn() as c:
        c.execute("UPDATE invoices SET final_decision=?, note=? WHERE id=? AND decision='REVIEW'", (final, note, i))
    audit("resolved:" + action, i, note)

def reset():
    with conn() as c: c.execute("DELETE FROM invoices"); c.execute("DELETE FROM audit"); c.execute("DELETE FROM sqlite_sequence WHERE name IN ('invoices','audit')")
