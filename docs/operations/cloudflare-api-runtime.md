# Yemeni Judiciary: Vercel + Neon + Cloudflare runtime

## Target architecture

The production architecture is limited to the three services selected for this platform:

1. **Vercel** hosts the FastAPI application and browser UI. It handles authentication, owner-scoped intake jobs, PDF page rendering with PyMuPDF, job status, and secure callbacks.
2. **Neon PostgreSQL** stores users, cases, legal data, durable intake jobs, per-page OCR checkpoints, and extracted text.
3. **Cloudflare** provides the private R2 bucket, Queue, intake Worker, and Workers AI inference.

There is no Cloudflare API Container, Render OCR service, Gemini dependency, or separately managed Linux server in this design.

## Existing Cloudflare resources

- Intake Worker: `yemeni-judiciary-intake`
- Private R2 bucket: `yemeni-judiciary-files`
- Queue: `judiciary-intake-pages`
- Workers AI binding: `AI`
- OCR model: `@cf/moondream/moondream3.1-9B-A2B`

Keep the existing bucket and queue. Do not create duplicates.

## Worker configuration

Encrypted secrets:

- `INTAKE_QUEUE_TOKEN`: must match the Vercel environment variable.
- `VERCEL_AUTOMATION_BYPASS_SECRET`: optional for protected Preview callbacks only.

Non-secret variable:

- `INTAKE_CALLBACK_URL`: exact approved HTTPS Vercel origin. Use the production custom domain for production and the matching branch hostname for Preview.

The Worker validates the callback hostname against the Yemeni Judiciary Vercel project. It sends the Vercel Preview bypass header only when the optional bypass secret is present.

Required bindings:

- `AI` — Cloudflare Workers AI.
- `INTAKE_FILES` — existing private R2 bucket.
- `INTAKE_QUEUE` — existing queue producer and consumer.

## Vercel environment

Required for the asynchronous pipeline:

- `INTAKE_QUEUE_WORKER_URL=https://yemeni-judiciary-intake.albyysks.workers.dev`
- `INTAKE_QUEUE_TOKEN` — same encrypted value as the Worker.
- `NEON_DATABASE_URL`
- Existing R2 upload credentials/settings used by the current storage adapter.

Optional:

- `INTAKE_CALLBACK_TOKEN` — if configured, it must match the Worker callback token.
- `VERCEL_AUTOMATION_BYPASS_SECRET` remains on the Worker only; do not expose it to browser code.

Never print or commit secret values.

## End-to-end data flow

1. The browser authenticates with the Vercel FastAPI API.
2. The API creates a short-lived owner-scoped upload authorization. The browser uploads the PDF directly to Cloudflare R2 through the intake Worker.
3. Vercel stores the owner-scoped object reference and creates an `intake_jobs` row in Neon.
4. Vercel submits a PDF job to the existing Cloudflare Queue.
5. The queue consumer calls Vercel's authenticated `/api/v1/internal/intake-jobs/render` endpoint. Vercel reads the source PDF from R2, renders up to the configured page limit with PyMuPDF, and stores page PNGs in R2.
6. The Worker registers the page count in Neon through Vercel and enqueues individual page messages.
7. The Worker fetches each PNG from R2 and calls the Moondream 3.1 model using the Workers AI binding. The prompt requests verbatim Arabic transcription and explicitly forbids summaries or invented text.
8. The Worker posts the transcription to Vercel's authenticated `/api/v1/internal/intake-jobs/page` endpoint.
9. Vercel persists the text and page/job status in Neon. The browser polls the owner-scoped status endpoint and displays the extracted text and any page errors.

The `/ocr-image` Worker endpoint provides the same authenticated Workers AI OCR for single-image uploads. The legacy Render OCR URL and Gemini Vision fallback are not used.

## Readiness contract

The intake Worker is ready only when all of the following are true:

- Queue binding exists.
- R2 binding exists.
- Workers AI binding exists.
- Shared authentication secret exists.
- Callback URL is HTTPS and belongs to the approved Yemeni Judiciary Vercel project.
- OCR dispatch identifies `cloudflare-workers-ai-moondream`.

The Vercel readiness endpoint must treat this Worker result as the hosted OCR dependency. A configured but unreachable worker is degraded, never ready.

## Verification gates

Before production activation:

1. Deploy a Vercel Preview from the work branch.
2. Deploy/test the Worker version with AI, R2, and Queue bindings without replacing production traffic prematurely.
3. Set matching preview secrets and callback origin.
4. Confirm the Worker `/health` response is ready.
5. Upload a small scanned Arabic court PDF.
6. Verify R2 upload, PDF rendering, queue delivery, Workers AI OCR, authenticated callback, Neon persistence, and visible text in the UI.
7. Test duplicate delivery, retries, blank-page failure, page ownership, and re-opening the job after refresh.

Only after those gates pass should the production Worker callback and Vercel production configuration be changed.
