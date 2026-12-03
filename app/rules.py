"""Stage 3+: validation, vendor check, duplicate detection, PO matching, tolerance, decision.
Every check writes a trace entry (what was checked, what was found) and, when it matters, a reason with a severity:
  reject = stop, do not pay      review = a human must look      (no reasons) = approve"""
import re
from datetime import date, timedelta
from . import ledger
from .extract import guess_vendor

def _toks(t): return {w[:-1] if w.endswith("s") and len(w) > 3 else w for w in re.findall(r"[a-z]{3,}", t.lower())}

def match_items(items, plines, cfg):
    """Match each invoice line to the closest PO line by wording, then compare price and quantity."""
    for it in items:
        a, best = _toks(it["description"]), (0, None)
        for pl in plines:
            b = _toks(pl["description"])
            if a and b and len(a & b) / min(len(a), len(b)) > best[0]: best = (len(a & b) / min(len(a), len(b)), pl)
        fl, pl = [], best[1] if best[0] >= 0.5 else None
        it["po_line"] = pl["line_no"] if pl else None
        if not pl: fl.append("not on PO")
        else:
            if it["unit_price"] > pl["unit_price"] * (1 + cfg["tolerance_pct"] / 100) + 0.005: fl.append(f"unit price {it['unit_price']:,.2f} above PO {pl['unit_price']:,.2f}")
            if it["qty"] > pl["qty"]: fl.append(f"qty {it['qty']:g} above PO {pl['qty']:g}")
        it["flags"] = fl
    return items

def ref_lookup(v, pos, lines):
    """No 'PO-1234' on the invoice? Look for any of this vendor's PO numbers written another way ('order 1007', 'your ref 1007')."""
    text = "\n".join(lines); hits = []
    for p in pos.values():
        d = p["po_number"].split("-")[-1]
        if p["vendor_id"] == v["id"] and re.search(rf"(?<![\d.,$]){d}(?!\d|[.,]\d)", text): hits.append(p)
    return hits[0] if len(hits) == 1 else None

def evaluate(fields, lines, items, file_hash, as_of, cfg, trace, exclude_id=None):
    R, T = [], (lambda s, st, d: trace.append({"step": s, "status": st, "detail": d}))
    why = lambda sev, t: R.append({"sev": sev, "text": t})
    g = lambda k: (fields.get(k) or {}).get("value")
    out = {"reasons": R, "po_number": None, "po_match": "none", "balance": None, "vendor_id": None, "vendor_name": None, "invoice_key": None}
    vendors, pos = ledger.vendors(), ledger.pos()
    total = g("total")

    # 1. completeness: without these three we cannot safely pay or de-duplicate
    names = {"invoice_number": "invoice number", "invoice_date": "invoice date", "total": "total amount"}
    miss = [n for k, n in names.items() if not g(k)]
    if miss:
        T("Completeness", "fail", "Missing: " + ", ".join(miss)); why("review", "Critical information missing: " + ", ".join(miss) + ". Ask the vendor to resend.")
    else: T("Completeness", "pass", "Invoice number, date and total all present")

    # 2. arithmetic
    sub, tax = g("subtotal"), g("tax")
    if sub is not None and tax is not None and total is not None and fields["subtotal"]["source"] != "derived":
        if abs(sub + tax - total) > 0.02:
            T("Arithmetic", "fail", f"Subtotal {sub:,.2f} + tax {tax:,.2f} = {sub+tax:,.2f}, but invoice total is {total:,.2f}")
            why("review", f"Arithmetic does not add up: subtotal + tax = {sub+tax:,.2f} but total says {total:,.2f}.")
        else: T("Arithmetic", "pass", f"{sub:,.2f} + {tax:,.2f} = {total:,.2f}")
    elif total is not None: T("Arithmetic", "info", "Tax not itemised (bundled in total), so the sum cannot be cross-checked")
    if items and sub is not None and abs(sum(i["amount"] for i in items) - sub) > 0.02:
        s = sum(i["amount"] for i in items); T("Line items", "fail", f"Items sum to {s:,.2f}, subtotal says {sub:,.2f}"); why("review", "Line items do not sum to the subtotal.")

    bad = [i for i in items if not i.get("calc_ok", True)]
    if bad: T("Line arithmetic", "fail", "; ".join(f"'{i['description'][:40]}': {i['qty']:g} x {i['unit_price']:,.2f} is not {i['amount']:,.2f}" for i in bad)); why("review", "A line's quantity x unit price does not equal its amount.")
    elif items: T("Line arithmetic", "pass", f"{len(items)} line(s): quantity x unit price matches every amount")


    # 3. dates
    d = g("invoice_date")
    if d:
        dt = date.fromisoformat(d)
        if dt > as_of + timedelta(days=1): T("Date", "fail", f"{d} is in the future"); why("review", f"Invoice dated in the future ({d}).")
        elif (as_of - dt).days > cfg["max_invoice_age_days"]: T("Date", "fail", f"{d} is over {cfg['max_invoice_age_days']} days old"); why("review", f"Invoice is stale ({d}).")
        else: T("Date", "pass", f"{d} is plausible")

    # 4. vendor
    raw, v, kind, ratio = guess_vendor(lines, vendors, cfg["vendor_lookalike_ratio"])
    vendor_ok = False
    if kind == "exact" and v["status"] == "approved":
        vendor_ok = True; out.update(vendor_id=v["id"], vendor_name=v["name"]); T("Vendor", "pass", f"Matched approved vendor {v['name']} ({v['id']})")
    elif kind == "exact" and v["status"] in ("blocked", "suspended"):
        out.update(vendor_id=v["id"], vendor_name=v["name"]); T("Vendor", "fail", f"{v['name']} is {v['status']}"); why("reject", f"Vendor {v['name']} is {v['status']}. Do not pay.")
    elif kind == "exact":
        out.update(vendor_id=v["id"], vendor_name=v["name"]); T("Vendor", "fail", f"{v['name']} is not approved (status: {v['status']})"); why("review", f"Vendor {v['name']} is not marked approved. Procurement must confirm its status before payment.")
    elif kind == "lookalike":
        out["vendor_name"] = raw; T("Vendor", "fail", f"'{raw}' is {int(ratio*100)}% similar to approved vendor {v['name']} but not the same name")
        why("review", f"Possible lookalike of approved vendor {v['name']}. Confirm the vendor's identity before processing.")
    else:
        out["vendor_name"] = raw; T("Vendor", "fail", f"'{raw}' is not in the approved vendor list"); why("review", f"Vendor '{raw}' is not on the approved list. Procurement must onboard it first.")

    rate = v.get("tax_rate") if (vendor_ok and v) else None
    if rate is not None and sub is not None and tax is not None:
        exp = round(sub * rate, 2)
        if abs(tax - exp) > max(1.0, 0.01 * exp): T("Tax rate", "fail", f"Tax {tax:,.2f} is not {rate:.1%} of {sub:,.2f} (expected {exp:,.2f}); this vendor normally charges {rate:.1%}"); why("review", f"Tax rate differs from this vendor's usual {rate:.1%}.")
        else: T("Tax rate", "pass", f"Tax {tax:,.2f} = {rate:.1%} of {sub:,.2f}, this vendor's usual rate")
    elif rate is not None and total is not None and tax is None: T("Tax rate", "info", f"Tax is bundled in the total; at this vendor's usual {rate:.1%} the pre-tax amount would be about {total / (1 + rate):,.2f}")

    # 5. duplicates
    key = None
    if g("invoice_number"):
        key = re.sub(r"^(INVOICE|INV)", "", re.sub(r"[^A-Z0-9]", "", g("invoice_number").upper())); out["invoice_key"] = key
    dup_reject = False
    seen = ledger.file_seen(file_hash, exclude_id)
    if seen: dup_reject = True; T("Duplicate", "fail", f"Identical file already processed (record #{seen['id']})"); why("reject", f"This exact file was already submitted (record #{seen['id']}).")
    elif vendor_ok and key:
        pr = ledger.prior(v["id"], exclude_id)
        exact = next((p for p in pr if p["invoice_key"] == key), None)
        near = next((p for p in pr if p["invoice_key"] != key and total is not None and p["total"] == total and d and p["inv_date"]
                     and abs((date.fromisoformat(d) - date.fromisoformat(p["inv_date"])).days) <= cfg["fuzzy_duplicate_days"]), None)
        if exact:
            dup_reject = True; T("Duplicate", "fail", f"Same vendor and invoice number as #{exact['id']} ({exact['invoice_no']}) after ignoring punctuation")
            why("reject", f"Duplicate of earlier invoice {exact['invoice_no']} (record #{exact['id']}). Numbers match once punctuation is ignored.")
        elif near:
            T("Duplicate", "warn", f"Different number but same vendor, same amount and within {cfg['fuzzy_duplicate_days']} days of #{near['id']}")
            why("review", f"Possible duplicate of {near['invoice_no']} (record #{near['id']}): same vendor and amount, different invoice number.")
        else: T("Duplicate", "pass", "No earlier invoice with this vendor and number, amount or date pattern")
    else: T("Duplicate", "info", "Skipped: needs a confirmed vendor and an invoice number")

    # 6. PO match + 7. balance
    if dup_reject: T("PO match", "info", "Skipped: invoice already rejected as a duplicate")
    elif not vendor_ok: T("PO match", "info", "Skipped: vendor not confirmed")
    else:
        po, ref = None, g("po_number")
        def rem(p): return round(p["amount"] - ledger.billed(p["po_number"], exclude_id) - ledger.pending_billed(p["po_number"], exclude_id), 2)
        def tol(p):
            # A fixed currency tolerance must not exceed a sensible share of a small PO.
            cap = p["amount"] * cfg.get("tolerance_max_pct", 5.0) / 100
            return round(min(max(cfg["tolerance_abs"], cfg["tolerance_pct"] / 100 * p["amount"]), cap), 2)
        if ref:
            po = pos.get(ref)
            if not po: T("PO match", "fail", f"{ref} does not exist"); why("review", f"Referenced {ref} was not found in purchase orders.")
            elif po["vendor_id"] != v["id"]:
                T("PO match", "fail", f"{ref} belongs to a different vendor"); why("review", f"{ref} was issued to another vendor. Possible mis-reference."); po = None
            else: out["po_match"] = "explicit"; T("PO match", "pass", f"Explicit reference {ref}: {po['description']} ({po['amount']:,.2f})")
        elif (hit := ref_lookup(v, pos, lines)):
            po = hit; out["po_match"] = "reference"; T("PO match", "pass", f"No 'PO-' label, but the invoice mentions {hit['po_number'][3:]}, which is this vendor's {hit['po_number']} ({hit['description']})")
        elif total is not None:
            cands = []
            for p in pos.values():
                if p["vendor_id"] != v["id"] or rem(p) <= 0.005: continue
                toks = {w for w in re.findall(r"[a-z]{4,}", p["description"].lower())}
                ov = len([w for w in toks if w in "\n".join(lines).lower()]) / max(1, len(toks))
                amt = abs(total - rem(p)) <= tol(p)
                cands.append((round((0.7 if amt else 0) + 0.3 * ov, 2), p, amt, ov))
            cands.sort(key=lambda c: -c[0])
            desc = "; ".join(f"{c[1]['po_number']} score {c[0]} (amount {'matches' if c[2] else 'differs'}, wording overlap {int(c[3]*100)}%)" for c in cands[:3]) or "none"
            if cands and cands[0][0] >= cfg["implied_po_min_confidence"] and (len(cands) == 1 or cands[0][0] - cands[1][0] >= 0.2):
                po = cands[0][1]; out["po_match"] = "implied"
                T("PO match", "pass", f"No PO reference on invoice. Inferred {po['po_number']} from vendor, amount and wording. Candidates: {desc}")
            elif cands and cands[0][0] >= 0.7:
                T("PO match", "fail", f"No PO reference and more than one plausible PO. Candidates: {desc}")
                why("review", "No PO reference and the match is ambiguous: " + ", ".join(c[1]["po_number"] for c in cands if c[0] >= 0.7) + ". A person must pick the right PO.")
            else:
                T("PO match", "fail", f"No PO reference and no open PO fits. Candidates: {desc}"); why("review", "No PO reference and no open PO fits this vendor and amount.")
        if po:
            out["po_number"] = po["po_number"]
            cur, pcur = g("currency"), po["currency"]
            if cur and cur != pcur: T("Currency", "fail", f"Invoice {cur} vs PO {pcur}"); why("review", f"Currency mismatch: invoice {cur}, PO {pcur}.")
            if total is not None:
                before, pending, r_, t_ = ledger.billed(po["po_number"], exclude_id), ledger.pending_billed(po["po_number"], exclude_id), rem(po), tol(po)
                after = round(r_ - total, 2)
                out["balance"] = {"po_amount": po["amount"], "billed_before": before, "pending_before": pending, "this_invoice": total, "remaining_after": after, "tolerance": round(t_, 2)}
                if total <= r_ + t_:
                    kind_ = "Fully bills the PO" if abs(after) <= t_ else f"Partial billing, {after:,.2f} still open"
                    T("Amount vs PO", "pass", f"Invoice {total:,.2f} vs available {r_:,.2f} after {before:,.2f} approved and {pending:,.2f} awaiting review (tolerance ±{t_:,.2f}). {kind_}")
                elif r_ <= 0.005:
                    T("Amount vs PO", "fail", f"{po['po_number']} is fully billed or reserved ({before:,.2f} approved + {pending:,.2f} awaiting review of {po['amount']:,.2f}); this invoice adds {total:,.2f}")
                    why("review", f"{po['po_number']} is fully billed or reserved by invoices awaiting review. This invoice would exceed the available PO balance by {total - r_:,.2f}.")
                else:
                    T("Amount vs PO", "fail", f"Invoice {total:,.2f} exceeds available {r_:,.2f} (after {before:,.2f} approved + {pending:,.2f} awaiting review) by {total - r_:,.2f} (tolerance ±{t_:,.2f})")
                    why("review", f"Invoice exceeds the remaining PO balance by {total - r_:,.2f}, beyond tolerance.")

    if out["po_number"] and not dup_reject:
        plines = ledger.po_lines(out["po_number"]); pn = out["po_number"]; rt = rate or 0
        if items and plines:
            match_items(items, plines, cfg); grn = ledger.receipts(pn)
            if grn:
                for i in items:
                    if i["po_line"] in grn and i["qty"] > grn[i["po_line"]]: i["flags"].append(f"only {grn[i['po_line']]:g} received, invoiced {i['qty']:g}")
                T("Goods receipt", "pass" if not any("received" in f for i in items for f in i["flags"]) else "fail", "3-way match: invoiced quantities compared with goods received")
            else: T("Goods receipt", "info", "No goods-receipt data for this PO (service or not yet received); 3-way match skipped")
            bad = [i for i in items if i["flags"]]
            if bad:
                T("Line items vs PO", "fail", "; ".join(f"'{i['description'][:45]}': {', '.join(i['flags'])}" for i in bad)); why("review", f"{len(bad)} line(s) do not match {pn}: " + "; ".join(f"'{i['description'][:30]}' ({', '.join(i['flags'])})" for i in bad))
            else: T("Line items vs PO", "pass", f"All {len(items)} line(s) match {pn} lines on wording, price and quantity")
        elif not items and plines and total is not None:
            tol_ = max(cfg["tolerance_abs"], cfg["tolerance_pct"] / 100 * total)
            import itertools
            hit_ = None
            for n in range(len(plines), 0, -1):
                for combo in itertools.combinations(plines, n):
                    if abs(round(sum(c["amount"] for c in combo) * (1 + rt), 2) - total) <= tol_: hit_ = combo; break
                if hit_: break
            if hit_:
                out["breakdown"] = [{"description": c["description"], "amount": c["amount"]} for c in hit_]
                T("Bundled breakdown", "pass", f"Invoice has no item table. Its total equals {'all' if len(hit_) == len(plines) else 'part'} of {pn}: " + " + ".join(c["description"][:30] for c in hit_) + (f" plus {rt:.0%} tax" if rt else ""))
            else: T("Bundled breakdown", "info", f"Invoice has no item table and its total does not equal any combination of {pn} lines (milestone or partial billing?)")

    # 8. policy
    lim = cfg.get("approval_limits", {}).get(g("currency") or cfg["default_currency"], cfg["approval_limit"])
    if total is not None and total > lim:
        T("Approval limit", "fail", f"{total:,.2f} is above the {lim:,.0f} auto-approval limit"); why("review", "Above auto-approval limit: needs manager sign-off.")
    elif total is not None: T("Approval limit", "pass", f"Within the {lim:,.0f} auto-approval limit")

    sev = {r["sev"] for r in R}
    out["decision"] = "REJECT" if "reject" in sev else "REVIEW" if "review" in sev else "APPROVE"
    out["headline"] = {"REJECT": R[0]["text"] if R else "", "REVIEW": R[0]["text"] if R else "", "APPROVE": "All checks passed" + ({"implied": f". {out['po_number']} was inferred (not stated on the invoice).", "reference": f". {out['po_number']} was found from a reference in the text."}.get(out["po_match"], "."))}[out["decision"]]
    if out["decision"] == "REJECT": out["headline"] = next(r["text"] for r in R if r["sev"] == "reject")
    return out
