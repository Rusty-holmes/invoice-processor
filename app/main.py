import asyncio, base64, csv, hashlib, hmac, io, json, os, re, time, uuid
from collections import defaultdict
from pathlib import Path
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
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
    if request.method == "POST" and path.startswith(("/api/process", "/api/demo", "/api/run/", "/api/pos/import")):   # protects free APIs and upload resources from abuse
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

@app.post("/api/pos/import")
async def import_pos_csv(file: UploadFile = File(...)):
    """Import one session-private CSV; a row can describe a bundled PO or one PO line."""
    if AUTH: need("admin")
    body = await file.read()
    if len(body) > 2 * 1024 * 1024: raise HTTPException(413, "PO CSV must be 2 MB or smaller")
    try: rows = list(csv.DictReader(io.StringIO(body.decode("utf-8-sig"))))
    except UnicodeDecodeError: raise HTTPException(400, "Save the PO template as UTF-8 CSV")
    required = {"po_number", "vendor_name", "vendor_status", "po_description", "po_amount", "currency"}
    if not rows or not rows[0] or required - set(rows[0]):
        raise HTTPException(400, "CSV needs columns: " + ", ".join(sorted(required)))
    if len(rows) > 5000: raise HTTPException(413, "PO CSV is limited to 5,000 rows")
    def number(value, field, rowno, optional=False):
        if (value is None or not str(value).strip()) and optional: return None
        try: n = float(str(value).replace(",", "").strip())
        except (TypeError, ValueError): raise HTTPException(400, f"Row {rowno}: {field} must be numeric")
        if not __import__("math").isfinite(n) or n < 0: raise HTTPException(400, f"Row {rowno}: {field} must be a non-negative number")
        return n
    vendors_by_id, vendor_name_ids, pos_by_no, line_rows = {}, {}, {}, {}
    for n, raw in enumerate(rows, 2):
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
        pn = r.get("po_number", "").upper()
        name = r.get("vendor_name", "")
        status = r.get("vendor_status", "").lower()
        desc = r.get("po_description", "")
        currency = r.get("currency", "").upper()
        if not pn or not name or not desc: raise HTTPException(400, f"Row {n}: PO number, vendor name and PO description are required")
        if status not in {"approved", "pending", "blocked", "suspended"}: raise HTTPException(400, f"Row {n}: vendor_status must be approved, pending, blocked or suspended")
        if not re.fullmatch(r"[A-Z]{3}", currency): raise HTTPException(400, f"Row {n}: currency must be a 3-letter code such as USD or INR")
        amount = number(r.get("po_amount"), "po_amount", n)
        vid = r.get("vendor_id") or ("UP-" + hashlib.sha1(name.casefold().encode()).hexdigest()[:10].upper())
        aliases = [a.strip() for a in r.get("aliases", "").split(";") if a.strip()]
        tax = number(r.get("tax_rate"), "tax_rate", n, optional=True)
        vendor = {"id": vid, "name": name, "aliases": aliases, "status": status, "tax_rate": tax}
        oldv = vendors_by_id.get(vid)
        if oldv and oldv != vendor: raise HTTPException(400, f"Row {n}: vendor {vid} has inconsistent details")
        other_id = vendor_name_ids.get(name.casefold())
        if other_id and other_id != vid: raise HTTPException(400, f"Row {n}: vendor name {name!r} maps to more than one vendor_id")
        vendors_by_id[vid] = vendor; vendor_name_ids[name.casefold()] = vid
        po = {"po_number": pn, "vendor_id": vid, "description": desc, "amount": amount, "currency": currency}
        oldp = pos_by_no.get(pn)
        if oldp and oldp != po: raise HTTPException(400, f"Row {n}: repeated rows for {pn} must keep the same vendor, description, amount and currency")
        pos_by_no[pn] = po
        line_no, line_desc = r.get("line_no", ""), r.get("line_description", "")
        detail = [line_no, line_desc, r.get("qty", ""), r.get("unit_price", ""), r.get("line_amount", "")]
        if any(detail):
            if not all(detail[:2]) or any(not x for x in detail[2:]): raise HTTPException(400, f"Row {n}: PO lines need line_no, line_description, qty, unit_price and line_amount")
            try: ln = int(line_no)
            except ValueError: raise HTTPException(400, f"Row {n}: line_no must be an integer")
            if ln < 1: raise HTTPException(400, f"Row {n}: line_no must be at least 1")
            qty, unit, line_amount = number(detail[2], "qty", n), number(detail[3], "unit_price", n), number(detail[4], "line_amount", n)
            if qty <= 0 or abs(qty * unit - line_amount) > max(0.02, 0.01 * line_amount): raise HTTPException(400, f"Row {n}: qty x unit_price must match line_amount")
            received = number(r.get("received_qty"), "received_qty", n, optional=True)
            key = (pn, ln)
            line = {"po_number": pn, "line_no": ln, "description": line_desc, "qty": qty, "unit_price": unit, "amount": line_amount, "received_qty": received}
            if key in line_rows and line_rows[key] != line: raise HTTPException(400, f"Row {n}: duplicate line {ln} on {pn}")
            line_rows[key] = line
    if not pos_by_no: raise HTTPException(400, "No purchase orders found")
    ledger.init()
    if ledger.history(): raise HTTPException(409, "Reset this browser's demo ledger before replacing purchase orders")
    ledger.replace_procurement(list(vendors_by_id.values()), list(pos_by_no.values()), list(line_rows.values()))
    ledger.audit("import:purchase_orders", None, f"{len(pos_by_no)} POs, {len(vendors_by_id)} vendors, {len(line_rows)} lines")
    return {"ok": True, "purchase_orders": len(pos_by_no), "vendors": len(vendors_by_id), "lines": len(line_rows)}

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

def _event_stream(work):
    """Run work off the event loop and stream progress events as server-sent events."""
    async def generate():
        loop = asyncio.get_running_loop(); events = asyncio.Queue()
        def emit(event): loop.call_soon_threadsafe(events.put_nowait, event)
        def runner():
            try: emit({"type": "complete", "result": work(emit)})
            except HTTPException as e: emit({"type": "error", "status": e.status_code, "detail": e.detail})
            except Exception as e: emit({"type": "error", "status": 500, "detail": f"Run failed ({type(e).__name__}). Check server logs for details."})
            finally: emit(None)
        task = asyncio.create_task(asyncio.to_thread(runner))
        while True:
            try: event = await asyncio.wait_for(events.get(), timeout=15)
            except asyncio.TimeoutError:
                yield ": keep-alive\n\n"; continue
            if event is None: break
            yield "data: " + json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n\n"
        await task
    return StreamingResponse(generate(), media_type="text/event-stream", headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})

@app.post("/api/run/upload")
async def stream_upload(file: UploadFile = File(...)):
    data = await file.read()
    if len(data) > MAX_MB * 1024 * 1024: raise HTTPException(413, f"File over {MAX_MB} MB")
    return _event_stream(lambda emit: process(data, file.filename or "invoice.pdf", on_event=emit))

@app.post("/api/run/sample/{name}")
def stream_sample(name: str):
    p = SAMPLES / Path(name).name
    if not p.exists(): raise HTTPException(404, "no such sample")
    return _event_stream(lambda emit: process(p.read_bytes(), p.name, manifest()["as_of"], on_event=emit))

@app.post("/api/run/invoices/{i}/correct")
def stream_correct(i: int, c: Correct):
    allowed = {"invoice_number", "invoice_date", "total", "po_number", "currency"}
    f = {k: (float(v) if k == "total" and v not in (None, "") else v) for k, v in c.fields.items() if k in allowed}
    return _event_stream(lambda emit: reprocess(i, f, on_event=emit))

@app.post("/api/run/demo")
def stream_demo():
    if AUTH: raise HTTPException(403, "Demo is disabled in company mode")
    ledger.init(); ledger.reset(); results = []
    def work(emit):
        for s in manifest()["samples"]:
            emit({"type": "sample_started", "file": s["file"], "label": s["label"]})
            r = process((SAMPLES / s["file"]).read_bytes(), s["file"], manifest()["as_of"], on_event=lambda stage: emit({**stage, "file": s["file"]}))
            row = {"file": s["file"], "label": s["label"], "edge_case": s["edge_case"], "decision": r["decision"], "headline": r["headline"], "id": r["id"]}
            results.append(row); emit({"type": "sample_result", **row})
        return results
    return _event_stream(work)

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
