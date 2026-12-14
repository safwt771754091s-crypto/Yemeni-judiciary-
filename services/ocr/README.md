# Private Arabic OCR worker

Stateless Docker service for the Yemeni Judiciary case-intake pipeline.

- Tesseract OCR with Arabic and English language packs.
- Authenticated `POST /v1/ocr` (Bearer token); `GET /health` reports engine readiness.
- No database, file persistence, telemetry payloads, or document-content logging.
- 15 MiB upload limit and 40-million-pixel image limit.
- Deploy as a Docker web service using `services/ocr/Dockerfile` as the Dockerfile path and repository root as build context.
- Required secret: `OCR_SERVICE_TOKEN` (generate a long random value; never commit it).
- The API caller sends only rendered page images, not case metadata.
