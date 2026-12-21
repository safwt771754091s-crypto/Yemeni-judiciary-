# Private Arabic OCR worker

A small, stateless OCR service built from Tesseract OCR and its Arabic/English trained data. It is designed for the Yemeni Judiciary API's existing private-worker contract:

- `GET /health` returns `ok: true` only when Tesseract, required language data, and the service token are configured.
- `POST /v1/ocr` accepts multipart field `file`, requires `Authorization: Bearer <OCR_SERVICE_TOKEN>`, and returns `{"text":"..." }`.
- Uploaded images and extracted text are processed in memory and are not written to disk or a database.

## Build and run

```bash
docker build -f services/arabic-ocr/Dockerfile -t yemeni-judiciary-arabic-ocr .
docker run --rm -p 8080:8080 \
  -e OCR_SERVICE_TOKEN='replace-with-a-long-random-secret' \
  yemeni-judiciary-arabic-ocr
```

The worker supports PNG/JPEG/TIFF input. The main platform rasterizes PDF pages before calling it.

## Production boundary

This source is an open-source-based implementation using Tesseract and the Python packages listed in `requirements.txt`. It is not deployed by this commit. Do not point production traffic at it until it is deployed on an approved always-on compute service, the same strong token is configured on both sides, and a real Yemeni court-document OCR test passes. No paid host is provisioned automatically.
