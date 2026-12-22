# Asynchronous PDF intake worker

This Worker is the Cloudflare page-OCR consumer for the judiciary platform. It uses
Cloudflare Queues, the private R2 bucket, and Workers AI. It must call the Cloudflare
FastAPI Container API for job registration and page-result persistence. It must never
call Vercel.

## Required encrypted Worker secret

- `INTAKE_QUEUE_TOKEN`: shared authentication secret. It must match the value configured
  on the `yemeni-judiciary-api` Worker.

## Required non-secret Worker variable

- `INTAKE_CALLBACK_URL`: `https://yemeni-judiciary-api.albyysks.workers.dev`.
  The source rejects any `.vercel.app` callback host.

## Required bindings

- R2 bucket `yemeni-judiciary-files` as `INTAKE_FILES`.
- Queue `judiciary-intake-pages` as producer and consumer `INTAKE_QUEUE`.
- Workers AI binding `AI` for Arabic page OCR.

## Data flow

1. Browser requests an upload URL from the Cloudflare API and uploads the PDF directly to
   private R2. The browser never sends the PDF bytes to Vercel.
2. Browser sends only the R2 object key to the Cloudflare API.
3. The FastAPI Container on Cloudflare reads the PDF from R2, renders page images, stores
   those images in R2, and submits page references to this Worker.
4. This Worker registers the job with the Cloudflare API and sends page messages to
   `judiciary-intake-pages`.
5. Queue messages are OCR'd with Workers AI. Extracted text is sent back to the Cloudflare
   API Container and persisted in Neon PostgreSQL.
6. The browser polls the Cloudflare API for job status and extracted text.

## Deployment safety

The currently deployed Worker already has the queue, R2, and AI bindings. Do not create a
second queue or replace its production bindings. Deploy source changes only after the API
Container is healthy, then update `INTAKE_CALLBACK_URL` to the Cloudflare API host and
verify a complete Arabic scanned-PDF round trip.
