# Build:  docker build -t invoice-processor .            (with local OCR, needs ~600 MB RAM at runtime)
#         docker build --build-arg WITH_OCR=0 -t invoice-processor .   (small, fits 512 MB free hosts)
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PORT=10000
WORKDIR /app
ARG WITH_OCR=0
COPY requirements.txt requirements-ocr.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
 && if [ "$WITH_OCR" = "1" ]; then apt-get update && apt-get install -y --no-install-recommends libglib2.0-0 libgl1 && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir -r requirements-ocr.txt; fi
COPY . .
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
