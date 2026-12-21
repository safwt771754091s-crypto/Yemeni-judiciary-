FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
      tesseract-ocr tesseract-ocr-ara tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv/ocr
COPY services/arabic-ocr/requirements.txt ./requirements.txt
RUN pip install -r requirements.txt
COPY services/arabic-ocr/app ./app

RUN useradd --system --uid 10001 ocr && chown -R ocr:ocr /srv/ocr
USER ocr

EXPOSE 8080
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
