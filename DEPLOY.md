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
4. Open it, click **Run full demo**. All 13 rows should appear (the scanned one shows REVIEW with "OCR not installed" unless you enable remote OCR below).
5. **Keep it awake:** create a free monitor at UptimeRobot or cron-job.org that requests `https://YOUR-URL/healthz` every 10 minutes. Without this the first visitor (maybe your interviewer) waits a minute.

## Optional: make the scanned sample work online
Local OCR is too big for 512 MB, so use Gemini as a remote OCR (free key at aistudio.google.com/apikey; check current free limits). In Render, Environment tab, add:
`OCR_PROVIDER=gemini` and `GEMINI_API_KEY=...` (secret). The scan is transcribed remotely, then goes through the same rules and checks. I could not test this path without a key, so try it before your demo and treat the scan sample as a bonus.
Optional LLM fallback for odd layouts: `LLM_PROVIDER=groq` and `GROQ_API_KEY=...` (or `gemini`, `huggingface`).
Keys are secrets: never commit them. A per-IP limit (`RATE_LIMIT_PER_HOUR`, default 150) stops strangers burning your free quota.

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
