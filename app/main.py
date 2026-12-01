import base64, csv, hashlib, hmac, io, json, os, re, time, uuid
from collections import defaultdict
from pathlib import Path
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from . import ledger, llm, ocr, output
from .process import process, reprocess

try:
    from dotenv import load_dotenv; load_dotenv()   # optional: reads .env if python-dotenv is installed
except ImportError:
    pass
app = FastAPI(title="Invoice Processor")
ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples"
MAX_MB = 15

def manifest(): return json.loads((SAMPLES / "manifest.json").read_text())

AUTH = os.getenv("AUTH", "").lower() == "basic"
RANK = {"clerk": 1, "approver": 2, "admin": 3}

def basic_user(request):
    """users.json: {name: {salt, hash, role, limit}} (create with scripts/add_user.py). Roles: clerk < approver < admin."""
    try:
        name, pw = base64.b64decode(request.headers.get("authorization", "")[6:]).decode().split(":", 1)
        rec = json.loads((ROOT / "data" / "users.json").read_text())[name]
        h = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(rec["salt"]), 200_000).hex()
        if hmac.compare_digest(h, rec["hash"]): return {"name": name, "role": rec["role"], "limit": rec.get("limit"), "auth": True}
    except Exception: pass
    return None

def need(role):
    u = ledger.user()
    if RANK[u["role"]] < RANK[role]: raise HTTPException(403, f"Requires the {role} role (you are {u['role']})")

RATE = int(os.getenv("RATE_LIMIT_PER_HOUR", "150")); HITS = defaultdict(list)

@app.middleware("http")
async def session_and_limits(request: Request, call_next):
    path = request.url.path
    if path == "/healthz" or path.startswith("/static"): return await call_next(request)
    new = False
    if AUTH:   # company mode: HTTP Basic login, one shared ledger, roles enforced on the server
        u = basic_user(request)
        if not u: return Response("Login required", 401, headers={"WWW-Authenticate": 'Basic realm="Invoice Processor"'})
        ledger.set_user(u)
    else:      # public demo mode: every visitor gets a private ledger
        sid = request.cookies.get("sid"); new = not (sid and re.fullmatch(r"[a-f0-9]{32}", sid))
        if new: sid = uuid.uuid4().hex; ledger.cleanup_sessions()
        ledger.use_session(sid)
    if request.method == "POST" and path.startswith(("/api/process", "/api/demo")):   # protects free LLM quotas from abuse
        ip = (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "?")).split(",")[0].strip()
        HITS[ip] = [t for t in HITS[ip] if time.time() - t < 3600]
        if len(HITS[ip]) >= RATE: return JSONResponse({"detail": "Rate limit reached for this hour. Please try again later."}, 429)
        HITS[ip].append(time.time())
    resp = await call_next(request)
    if new: resp.set_cookie("sid", sid, max_age=7 * 86400, httponly=True, samesite="lax")
    return resp

@app.get("/healthz")
def healthz(): return {"ok": True}

@app.get("/api/me")
def me(): u = ledger.user(); return {"name": u["name"], "role": u["role"], "limit": u["limit"], "auth": u["auth"]}

@app.get("/api/analytics")
def analytics(): ledger.init(); return ledger.analytics()

@app.get("/api/audit")
def audit():
    need("admin"); ledger.init(); return ledger.audit_log()

class Correct(BaseModel):
    fields: dict

@app.post("/api/invoices/{i}/correct")
def correct(i: int, c: Correct):
    """Human fixes a field the system got wrong or could not read; every check re-runs."""
    allowed = {"invoice_number", "invoice_date", "total", "po_number", "currency"}
    f = {k: (float(v) if k == "total" and v not in (None, "") else v) for k, v in c.fields.items() if k in allowed}
    try: return reprocess(i, f)
    except KeyError: raise HTTPException(404, "not found")
    except ValueError: raise HTTPException(400, "Invalid value (check the total is a number and the date is YYYY-MM-DD)")

def _records(only_ready=True):
    ledger.init(); out = []
    for h in reversed(ledger.history()):
        rec = ledger.get(h["id"]); res = json.loads(rec["result"]); o = output.build(res, rec["final_decision"]); o["id"] = h["id"]; o["source_file"] = rec["filename"]
        if o["ready"] or not only_ready: out.append(o)
    return out

@app.get("/api/output-format")
def output_format(): return output.load_format()

@app.get("/api/invoices/{i}/output")
def invoice_output(i: int):
    ledger.init(); rec = ledger.get(i)
    if not rec: raise HTTPException(404, "not found")
    return output.build(json.loads(rec["result"]), rec["final_decision"])

@app.get("/api/invoices/{i}/output.csv")
def invoice_output_csv(i: int):
    o = invoice_output(i); return Response(output.to_csv([o]), media_type="text/csv", headers={"Content-Disposition": f"attachment; filename=invoice_{i}.csv"})

@app.get("/api/export/approved.csv")
def export_csv():
    """Everything approved and complete, in your format, one row per line item."""
    r = _records(); ledger.audit("export", None, f"csv {len(r)} invoices")
    return Response(output.to_csv(r), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=approved_invoices.csv"})

@app.get("/api/export/approved.json")
def export_json(): return _records()

IMPORTS = {"pos": ("purchase_orders.csv", "po_number,vendor_id,description,amount,currency"), "po_lines": ("purchase_order_lines.csv", "po_number,line_no,description,qty,unit_price,amount"),
           "receipts": ("goods_receipts.csv", "po_number,line_no,received_qty")}

@app.post("/api/import/{kind}")
async def import_data(kind: str, request: Request):
    """Load POs / PO lines / goods receipts / vendors exported from the ERP. Company mode and admin only."""
    if not AUTH: raise HTTPException(403, "Imports are disabled in public demo mode (set AUTH=basic)")
    need("admin"); body = (await request.body()).decode("utf-8-sig")
    if kind == "vendors":
        try: v = json.loads(body); assert all({"id", "name", "status"} <= set(x) for x in v)
        except Exception: raise HTTPException(400, "vendors must be JSON: a list of {id, name, status, ...}")
        (ROOT / "data" / "vendors.json").write_text(json.dumps(v, indent=1)); n = len(v)
    elif kind in IMPORTS:
        fn, head = IMPORTS[kind]; rows = list(csv.DictReader(io.StringIO(body)))
        if not rows or set(head.split(",")) - set(rows[0]): raise HTTPException(400, f"CSV must have columns: {head}")
        (ROOT / "data" / fn).write_text(body); n = len(rows)
    else: raise HTTPException(404, "unknown kind")
    ledger.init(); ledger.audit("import:" + kind, None, f"{n} rows"); return {"ok": True, "rows": n}

@app.get("/api/status")
def status(): return {"llm": llm.provider() or "off (rules only)", "ocr": ocr.engine(), "config": ledger.config()}

@app.get("/api/samples")
def samples(): return manifest()["samples"]

@app.get("/api/pos")
def pos(): ledger.init(); return ledger.po_table()

@app.get("/api/invoices")
def invoices(): ledger.init(); return ledger.history()

@app.get("/api/invoices/{i}")
def invoice(i: int):
    ledger.init(); r = ledger.get(i)
    if not r: raise HTTPException(404, "not found")
    out = json.loads(r["result"]); out.update(id=i, final_decision=r["final_decision"], note=r["note"]); return out

@app.post("/api/process")
async def upload(file: UploadFile = File(...)):
    data = await file.read()
    if len(data) > MAX_MB * 1024 * 1024: raise HTTPException(413, f"File over {MAX_MB} MB")
    return process(data, file.filename or "invoice.pdf")

@app.post("/api/process-sample/{name}")
def sample(name: str):
    p = SAMPLES / Path(name).name
    if not p.exists(): raise HTTPException(404, "no such sample")
    return process(p.read_bytes(), p.name, manifest()["as_of"])

@app.post("/api/demo")
def demo():
    """Reset the ledger and run every sample in order (order matters: split-PO and duplicate samples depend on earlier ones)."""
    if AUTH: raise HTTPException(403, "Demo is disabled in company mode")
    ledger.init(); ledger.reset(); m = manifest(); out = []
    for s in m["samples"]:
        r = process((SAMPLES / s["file"]).read_bytes(), s["file"], m["as_of"])
        out.append({"file": s["file"], "label": s["label"], "edge_case": s["edge_case"], "decision": r["decision"], "headline": r["headline"], "id": r["id"]})
    return out

@app.post("/api/reset")
def reset():
    if AUTH: raise HTTPException(403, "Reset is disabled in company mode (it would erase the audit trail)")
    ledger.init(); ledger.reset(); return {"ok": True}

class Resolve(BaseModel):
    action: str; note: str = ""

@app.post("/api/invoices/{i}/resolve")
def resolve(i: int, r: Resolve):
    if r.action not in ("approve", "reject"): raise HTTPException(400, "action must be approve or reject")
    need("approver"); ledger.init(); rec = ledger.get(i); u = ledger.user()
    if not rec: raise HTTPException(404, "not found")
    if r.action == "approve" and u["limit"] and abs(rec["total"] or 0) > u["limit"]: raise HTTPException(403, f"Above your approval limit of {u['limit']:,.0f}")
    if u["auth"] and r.action == "approve" and rec["actor"] == u["name"]: raise HTTPException(403, "Segregation of duties: the person who submitted an invoice cannot approve it")
    ledger.init(); ledger.resolve(i, r.action, r.note); return {"ok": True}

app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
@app.get("/")
def index(): return FileResponse(ROOT / "static" / "index.html")
