# Asynchronous PDF intake worker

This Worker is a source-only implementation scaffold for the durable PDF page queue.
It is intentionally not deployed or bound to the production queue.

## Required encrypted Worker secrets

- `INTAKE_QUEUE_TOKEN`: authenticates the Vercel producer endpoint.
- `INTAKE_CALLBACK_TOKEN`: authenticates callbacks into the Vercel API.
- `OCR_SERVICE_TOKEN`: the existing private OCR service token.

## Required non-secret Worker variables

- `OCR_SERVICE_URL`: base URL of the private OCR service.
- `INTAKE_CALLBACK_URL`: base URL of the Vercel application, ending before `/api/v1/internal/intake-jobs`.

## Required bindings

- R2 bucket `yemeni-judiciary-files` as `INTAKE_FILES`.
- Queue `judiciary-intake-pages` as producer and consumer `INTAKE_QUEUE`.

## Protocol

1. Vercel creates an owner-scoped job and calls `POST /enqueue-pdf` with its job id, file index and owner-scoped R2 staging key.
2. The Worker validates the request, reads the PDF from the private R2 binding and asks the OCR service for bounded page metadata.
3. The Worker calls the authenticated `/register` callback before sending one message per page.
4. The queue consumer OCRs one page per message and posts the text to the authenticated `/page` callback.
5. Vercel must verify job ownership and page identity, persist page text idempotently, and update aggregate progress.

The callback endpoints and the Vercel producer are not yet implemented. Do not deploy or activate this Worker until those endpoints, UI polling, and automated tests are complete. The queue currently has no active producer or consumer.
