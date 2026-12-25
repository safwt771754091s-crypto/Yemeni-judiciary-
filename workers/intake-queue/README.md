# Asynchronous PDF intake worker

This Worker dispatches page tasks from Cloudflare Queues and private R2 to the
Cloudflare FastAPI Container. Arabic OCR runs locally with Tesseract inside that
container; the Worker does not call Workers AI or Vercel.

## Required encrypted Worker secret

- `INTAKE_QUEUE_TOKEN`: shared authentication secret. It must match the value configured
  on the `yemeni-judiciary-api` Worker.

## Required non-secret Worker variable

- `INTAKE_CALLBACK_URL`: `https://yemeni-judiciary-api.albyysks.workers.dev`.
  The source rejects any `.vercel.app` callback host.

## Required bindings

- R2 bucket `yemeni-judiciary-files` as `INTAKE_FILES`.
- Queue `judiciary-intake-pages` as producer and consumer `INTAKE_QUEUE`.
- No AI binding is required. Tesseract and Arabic language data are installed in the API Container.

## Data flow

1. Browser requests an upload URL from the Cloudflare API and uploads the PDF directly to
   private R2. The browser never sends the PDF bytes to Vercel.
2. Browser sends only the R2 object key to the Cloudflare API.
3. The FastAPI Container on Cloudflare reads the PDF from R2, renders page images, stores
   those images in R2, and submits page references to this Worker.
4. This Worker registers the job with the Cloudflare API and sends page messages to
   `judiciary-intake-pages`.
5. The queue Worker fetches each PNG from R2 and posts it to the authenticated
   `/api/v1/internal/intake-jobs/ocr` endpoint. Tesseract runs in the Cloudflare API
   Container; the endpoint persists extracted text and page/job state in Neon PostgreSQL.
6. The browser polls the Cloudflare API for job status and extracted text.

## Deployment safety

The currently deployed Worker has queue and R2 bindings. The source no longer requires an
AI binding. Do not create a second queue or change production bindings during branch work.
Deploy source changes only after the API Container is healthy, then verify a complete
Arabic scanned-PDF round trip.
