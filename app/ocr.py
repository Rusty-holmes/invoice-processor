"""Optional OCR for scanned PDFs. Uses RapidOCR (free, local, pure pip). If not installed we say so instead of failing."""
import os
_engine = None

def local_available():
    if os.getenv("INVOICE_OCR", "").lower() == "off": return False   # lets you test the no-OCR path
    try:
        import rapidocr, onnxruntime, pypdfium2  # noqa
        return True
    except Exception:
        return False

def remote_configured(): return bool(os.getenv("GEMINI_API_KEY")) and os.getenv("OCR_PROVIDER", "").lower() in ("gemini", "auto")
def available(): return local_available() or remote_configured()
def engine():
    if local_available(): return "local"
    if remote_configured(): return "gemini (remote)"
    if os.getenv("OCR_PROVIDER", "").lower() in ("gemini", "auto"): return "off (missing GEMINI_API_KEY)"
    return "off"

def remote_gemini(data: bytes):
    """Low-memory option for small free hosts: ask Gemini (free tier) to transcribe the scan. The transcript still goes through the same rules and checks."""
    import base64, httpx
    if len(data) > 10 * 1024 * 1024: return None, "File too large for remote OCR"
    try:
        r = httpx.post(f"https://generativelanguage.googleapis.com/v1beta/models/{os.getenv('GEMINI_MODEL', 'gemini-3.5-flash-lite')}:generateContent",
                       headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]}, timeout=90,
                       json={"contents": [{"parts": [{"inline_data": {"mime_type": "application/pdf", "data": base64.b64encode(data).decode()}},
                                                     {"text": "Transcribe all text in this invoice exactly as written. Keep each table row on a single line, in reading order. Output plain text only. Do not add, correct or infer anything."}]}],
                             "generationConfig": {"temperature": 0}})
        r.raise_for_status(); return r.json()["candidates"][0]["content"]["parts"][0]["text"], None
    except Exception as e: return None, f"Remote OCR failed ({type(e).__name__})"

def run(data: bytes):
    """Returns (text, reason, engine). text is None when OCR is not possible."""
    global _engine
    if not local_available():
        if remote_configured(): t, why = remote_gemini(data); return t, why, "gemini (remote)"
        return None, "OCR not installed (pip install -r requirements-ocr.txt)", None
    try:
        import numpy as np, pypdfium2 as pdfium
        from rapidocr import RapidOCR
        _engine = _engine or RapidOCR()
        pdf = pdfium.PdfDocument(data)
        out = []
        for i in range(min(len(pdf), 5)):
            img = pdf[i].render(scale=2).to_pil().convert("RGB")
            result = _engine(np.array(img))
            if not result or not result.txts: continue
            # group boxes into lines by y position
            boxes = sorted(((b[0][1], b[0][0], t) for b, t in zip(result.boxes, result.txts)))
            rows, cur, last = [], [], None
            for y, x, t in boxes:
                if last is not None and abs(y - last) > 14: rows.append(cur); cur = []
                cur.append((x, t)); last = y
            rows.append(cur)
            out += ["  ".join(t for _, t in sorted(r)) for r in rows if r]
        return "\n".join(out), None, "local"
    except Exception as e:
        return None, f"OCR failed: {e}", None
