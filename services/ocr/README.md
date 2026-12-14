# Private local Arabic OCR worker

Stateless Docker service for the Yemeni Judiciary case-intake pipeline.

- Uses the vendored local Arabic OCR pipeline from `safwt771754091s-crypto/ocr-services`.
- Tesseract and the `ara`, `eng`, and `osd` language data are installed in this image.
- Preprocessing includes orientation detection and deskew; reading order is reconstructed from word geometry for RTL Arabic.
- Reads image files and PDFs, retaining trusted embedded PDF text per page and applying OCR to scanned pages.
- Returns text and page-level warnings; does not auto-correct names, case numbers, dates, or amounts.
- No Gemini, Groq, OpenAI, third-party OCR API, database, or persistent document storage is needed for OCR inference.
- Authenticated `POST /v1/ocr` (Bearer token); `GET /health` verifies the actual Tesseract binary and Arabic/English trained data.
- Request body limit: 15 MiB; image limit: 40 million pixels.
- Deploy as a Docker web service using `services/ocr/Dockerfile` with repository root as build context.
- Required secret: `OCR_SERVICE_TOKEN`; never commit it.

## Offline scope

OCR inference runs locally inside this container and does not call a model API. The hosted judiciary application still needs network connectivity to reach this private worker. Full no-internet use requires running the whole judiciary backend and its database on the same local network or machine.

## Source

Adapted from the owner's `ocr-services` repository. Experimental multi-model correction code is intentionally excluded: OCR readings remain unchanged and uncertain fields must be reviewed by a human.
