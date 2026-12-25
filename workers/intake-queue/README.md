# Asynchronous PDF intake and Arabic OCR

The judiciary intake pipeline uses only Vercel, Neon, and Cloudflare:

- Vercel hosts the FastAPI application, authentication, intake endpoints, and PDF page rendering.
- Neon PostgreSQL stores users, intake jobs, per-page OCR results, and case data.
- Cloudflare R2 stores private source PDFs and rendered page images.
- Cloudflare Queues schedules page work.
- The existing Cloudflare Worker uses its Workers AI binding and the Moondream 3.1 vision model for Arabic page transcription.

No Cloudflare Container, Render service, Gemini API, or separate Linux server is required.

## Required encrypted Worker secrets

- `INTAKE_QUEUE_TOKEN`: shared backend/Worker authentication token. It must match Vercel's `INTAKE_QUEUE_TOKEN`.
- `VERCEL_AUTOMATION_BYPASS_SECRET`: optional; used only when the callback targets a protected Vercel Preview deployment. Do not use it for the public production custom domain.

## Required non-secret Worker variable

- `INTAKE_CALLBACK_URL`: an approved HTTPS origin for this project's Vercel deployment. Production should use `https://yemeni-judiciary.vercel.app`; Preview may use the project's exact Vercel Git branch hostname.

The Worker validates the host against the Yemeni Judiciary Vercel project allowlist and sends the Vercel Preview bypass header only when the optional secret is configured.

## Required bindings

- Workers AI binding named `AI`.
- R2 bucket `yemeni-judiciary-files` as `INTAKE_FILES`.
- Queue `judiciary-intake-pages` as producer and consumer `INTAKE_QUEUE`.

## Required Vercel environment variables

- `INTAKE_QUEUE_WORKER_URL=https://yemeni-judiciary-intake.albyysks.workers.dev`
- `INTAKE_QUEUE_TOKEN` (same secret as the Worker)
- `INTAKE_CALLBACK_TOKEN` (optional; if set, it must match the Worker token)
- `NEON_DATABASE_URL`
- Existing R2/Worker upload settings required by `app/services/r2_storage.py`.

Do not put secrets in source files, commits, logs, or chat.

## Data flow

1. The authenticated browser requests an owner-scoped upload authorization from the Vercel API.
2. The browser uploads the PDF directly to the private R2 bucket through the Cloudflare intake Worker; the API stores only the owner-scoped object key in Neon.
3. Vercel creates an `intake_jobs` row and submits the PDF reference to the Cloudflare Queue.
4. The queue Worker calls the authenticated Vercel `/internal/intake-jobs/render` route. Vercel reads the PDF from R2, renders bounded page images with PyMuPDF, and stores those PNG pages in R2.
5. The Worker registers page counts with Vercel/Neon and enqueues each page.
6. The queue consumer reads each page image from R2 and invokes `@cf/moondream/moondream3.1-9B-A2B` through the `AI` binding with an Arabic verbatim-transcription prompt.
7. The Worker posts the extracted text to Vercel's authenticated `/internal/intake-jobs/page` callback. Vercel persists the page text and aggregate job state in Neon.
8. The browser polls the owner-scoped job endpoint and displays the extracted text and page-level failures.

The synchronous image OCR endpoint `/ocr-image` uses the same authenticated Workers AI model. Gemini and the legacy external OCR URL are not used as fallbacks.

## Deployment and verification

1. Deploy the Vercel branch preview and verify `/api/v1/health/ready`.
2. Deploy the Worker with the `AI`, R2, and Queue bindings; preserve the existing bucket and queue.
3. Set the Worker callback origin to the matching Vercel Preview URL and configure the shared token in both systems.
4. Confirm Worker `/health/auth` accepts the shared token and reports `cloudflare-workers-ai-moondream`, `ai_binding=true`, and a valid callback target.
5. Upload a small scanned Arabic PDF using an authenticated test account.
6. Verify the complete path: R2 source object → Neon job → Vercel PDF render → R2 page images → Cloudflare Queue → Workers AI OCR → Vercel callback → Neon extracted text → UI.
7. Verify retry behavior, duplicate callbacks, job ownership isolation, and that a blank OCR response is reported as a page failure rather than successful extraction.

Do not merge or change the production Worker until the preview round trip passes.
