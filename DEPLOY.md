# Deploying a free public link (keeps running until your demo)

Recommended: **Render free web service** + a free pinger. Facts below come from Render's docs and community reports as of late 2026; re-check Render's free-tier page before relying on them.

## What the free tier does
- Sleeps after **15 minutes** with no traffic; the next visit takes about **1 minute** to wake.
- Disk is **ephemeral** (wiped on restart/redeploy). Fine here: each visitor's ledger is rebuilt by "Run full demo".
- **750 free hours per month** per account. One service running 24/7 is about 720 to 744 hours, so it fits, but only if you run no other free web services in the same Render account.
- RAM is about **512 MB**. Local OCR peaked at ~490 MB in my test, so the deploy uses **no local OCR** (see below).
- Render may ask for a card at sign-up, reports vary. A card is not charged on the free plan.
- Hugging Face Docker Spaces would be a nice alternative, but their docs say creating Docker Spaces now needs a paid plan, so I did not use it.

## Steps (about 15 minutes)
1. Put this folder in a **GitHub** repo (`git init`, commit, push). Do not commit `.env`.
2. Render dashboard: **New + > Blueprint**, pick the repo. It reads `render.yaml` and builds the Dockerfile on the free plan. (Or New + > Web Service > Docker.)
3. Wait for the build (several minutes). You get `https://invoice-processor-xxxx.onrender.com`.
4. Open it, click **Run full demo**. All 16 sample rows should appear (scanned documents show REVIEW with "OCR not installed" unless you enable remote OCR below).
5. **Keep it awake:** create a free monitor at UptimeRobot or cron-job.org that requests `https://YOUR-URL/healthz` every 10 minutes. Without this the first visitor (maybe your interviewer) waits a minute.

## Turn on Gemini OCR and LLM
The Render Blueprint selects Gemini for remote OCR on scanned invoices, missing-field extraction, and an advisory second read of eligible REVIEWs. It uses Google's stable `gemini-3.5-flash-lite` model, which supports PDF input. To activate these, create a Gemini API key at [Google AI Studio](https://aistudio.google.com/apikey), then open the existing Render service's **Environment** page and add `GEMINI_API_KEY` as a secret. Save and redeploy. The app status will show the missing-key state until this is set, then `gemini (remote)` for OCR and `gemini` for LLM.

For eligible REVIEWs, Gemini compares a fresh reading to the extracted values and review findings. The result appears in the step-by-step trace. It is advisory only: it cannot edit invoice fields or change a decision; hard rejects and vendor/duplicate conflicts do not receive this pass.

Gemini receives scanned invoice PDFs for OCR and extracted invoice text for LLM fallback. Use demo invoices only. Google's Gemini API free tier may use submitted content to improve its products; review Google's current [pricing and data-use terms](https://ai.google.dev/gemini-api/docs/pricing/). Never commit the key. A per-IP limit (`RATE_LIMIT_PER_HOUR`, default 150) limits API use.

## Upload purchase orders
In the app's **Purchase orders** card, download `purchase_orders_template.csv`, fill it in, choose the CSV, and click **Import POs** before processing invoices. Required columns are `po_number`, `vendor_name`, `vendor_status`, `po_description`, `po_amount`, and `currency`. Vendor status must be `approved`, `pending`, `blocked`, or `suspended`; pending vendors go to review, while blocked/suspended vendors are rejected. One row can represent a bundled PO; use repeated PO rows with consistent PO details to include line items. Optional columns include vendor ID, aliases (separate multiple aliases with semicolons), tax rate, line number/description, quantity, unit price, line amount, and received quantity.

In public demo mode, uploaded procurement data is private to that browser's session and replaces the sample procurement list for that session. Import before processing invoices. To replace an import after processing, reset that browser's demo ledger first. Like the invoice history, uploads live on Render's ephemeral disk and can be cleared by a restart or redeploy.

## How it behaves with many visitors
Each visitor gets their own ledger (cookie-based), so an interviewer's demo is not disturbed by anyone else. Old session files are deleted after 3 days.

## Demo-day checklist
- [ ] Open the link 5 minutes before and click Run full demo (warms it up and proves it works).
- [ ] Confirm the pinger shows green.
- [ ] Have the same app running locally as a backup: `python run.py`. For a public link from your laptop: `cloudflared tunnel --url http://localhost:8000` (free, needs your laptop on).
- [ ] If anything is slow, say "free-tier cold start" and refresh once.

## Other free options
- **Oracle Cloud Always Free VM**: genuinely always on and enough RAM for OCR, but setup is longer and a card is required for sign-up.
- **Your own laptop + tunnel**: zero hosting limits, but only live while the laptop is on.
