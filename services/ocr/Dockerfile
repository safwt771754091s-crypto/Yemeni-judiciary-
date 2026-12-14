FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_ENV=production \
    DEFAULT_LANGUAGES=ara+eng \
    MAX_UPLOAD_MB=15 \
    MAX_PAGES=50 \
    MAX_IMAGE_PIXELS=40000000 \
    REQUEST_TIMEOUT_SECONDS=120

RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr tesseract-ocr-ara tesseract-ocr-eng tesseract-ocr-osd \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY services/ocr/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY services/ocr/app.py ./app.py
COPY services/ocr/ocr_engine ./ocr_engine
RUN python -c "from ocr_engine.vision import engine, pipeline; info=engine.engine_info(); assert info.available and {'ara','eng'}.issubset(set(info.languages)), info"
RUN useradd --create-home --uid 10001 ocr && chown -R ocr:ocr /srv
USER ocr
EXPOSE 8080
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-8080}"]
