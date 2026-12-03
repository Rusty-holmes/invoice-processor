# Invoice Processor: PDF in, reasoned decision and structured record out

Upload a vendor invoice PDF (text or scan). The system extracts every field and line item, checks it against your purchase orders, returns **APPROVE / REVIEW / REJECT** with every step visible, and outputs a clean record **in the format you define**. Anything it is unsure about goes to a person instead of being guessed. Nothing is paid or sent anywhere.

Free and offline by default: no keys, no accounts.

## Run it (Windows, Mac, Linux; Python 3.10+)
```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python run.py                      # opens http://localhost:8000
```
Click **Run full demo** (16 sample documents). Uploads, sample runs, corrections, and the full demo stream each process stage into a live timeline while work is executing. Afterward, the full execution report stays collapsed until opened; the dashboard keeps history, decisions, and structured outputs available. Click any demo row for extracted fields, line items, and its report.
Tests: `python -m tests.test_samples`, `python -m tests.test_output`, `python -m tests.test_llm_fallback`.

## Process map
1. **Ingest**: must be a readable PDF; corrupt or encrypted files go to REVIEW.
2. **Text**: machine-readable text, or OCR for scans (optional). No OCR available means REVIEW with that reason.
3. **Extract** (rules): vendor, invoice number, date, due date, PO, currency, subtotal, tax (including split CGST/SGST), total, GSTIN, line items including descriptions wrapped over several lines. Indian number grouping (1,18,000.00) supported.
4. **Fallback ladder**: rules, then an optional free LLM for missing fields or a second, advisory reading of recoverable REVIEWs. The second reading checks invoice fields against source text and appears in the trace; it never edits extracted values or changes the decision. Unsupported claims are discarded. Hard REJECTs and procurement identity/duplicate conflicts are not sent for this second pass. A person can correct a REVIEW in the UI and every check re-runs.
5. **Validate**: required fields, subtotal + tax = total, line arithmetic, dates, tax rate vs the vendor's usual rate.
6. **Vendor**: approved list, lookalike names, suspended vendors.
7. **Duplicates**: same file, or same vendor + invoice number ignoring punctuation (reject); same vendor + amount within 30 days (review).
8. **PO match**: explicit `PO-1234`, or any of the vendor's PO numbers written another way, or inferred from vendor + amount + wording. Ambiguous means a person decides.
9. **Amount vs PO balance**: approved invoices and unresolved REVIEW invoices reserve PO value, so separate partial invoices accumulate without spending the balance twice. Tolerance is the greater of the configured absolute and percentage values, capped at 5% of the PO amount so a fixed tolerance cannot overwhelm small POs. An overage beyond tolerance goes to REVIEW for a person (not automatic rejection). **Line items vs PO lines** (price, quantity, not-on-PO); **goods received vs invoiced quantity**; approval limit per currency.
10. **Bundled invoices** (no item table): the PO's lines explain the total.
11. **Decision + explanation**: REJECT on a hard failure, REVIEW on any soft one, else APPROVE. People resolve REVIEW items in the UI; the original system decision is kept.

## Edge cases included
Split PO billing (02, 03, 04) · missing PO, inferred or ambiguous (05, 06) · duplicate in disguise INV2041 vs INV-2041 (07) · scanned image (08) · missing invoice number/date (09) · lookalike vendor (10) · wrong tax/arithmetic/price (11) · wrapped long item names (12) · bundled lump sum explained by the PO (13) · India GST, INR and lakh-style numbers (15) · billed more than received (16) · scanned POS receipt with a seller order number that must not be mistaken for a buyer PO or invoice number (17).

## Your output format
`data/output_format.json` controls column names, which field feeds each column, date format, decimals and required columns. CSV is one row per line item with the invoice header repeated; JSON is nested. `ready: true` means approved and complete, otherwise `problems` says why.
Endpoints: `GET /api/invoices/{id}/output(.csv)`, `GET /api/export/approved.csv|json`.

## Data you control (`data/`)
`output_format.json`, `vendors.json`, `purchase_orders.csv`, `purchase_order_lines.csv`, `goods_receipts.csv`, `config.json`.

## Optional extras
- Scans: `pip install -r requirements-ocr.txt`, or `OCR_PROVIDER=gemini` + `GEMINI_API_KEY` for low-memory hosts. Sample 17 is a user-provided scanned restaurant receipt and deliberately has no invoice number or buyer PO label; its matching PO is seeded so OCR/LLM behavior and conservative review can be demonstrated.
- LLM fallback: copy `.env.example` to `.env`; `LLM_PROVIDER=gemini|groq|huggingface|ollama` (or a comma list). Free tiers have small limits that change; Ollama is local.
- Company mode: `AUTH=basic` plus `python scripts/add_user.py alice approver --limit 25000` for logins, roles, segregation of duties, a tamper-evident audit log and ERP CSV imports. Off by default.
- Public link: see `DEPLOY.md`.

## Assumptions and limits
PO amounts include tax; one currency per PO; DD/MM dates. Rules target common English layouts. Not yet built: email ingestion, multi-invoice PDFs, image uploads, ERP connectors, product-code matching. Test on a few hundred of your real invoices before relying on it. Single server with SQLite.
