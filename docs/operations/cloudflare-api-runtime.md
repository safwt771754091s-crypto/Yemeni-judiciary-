# Cloudflare-only case intake and OCR runtime

## Target architecture

The public intake API and all file-processing code run in Cloudflare:

1. The existing Vercel deployment serves the browser UI only. The intake page points its
   API calls to `https://yemeni-judiciary-api.albyysks.workers.dev`.
2. The browser asks the Cloudflare FastAPI Container API for a short-lived R2 upload URL,
   then uploads the file bytes directly from the browser to the private R2 bucket.
3. The browser sends only the owner-scoped R2 object key to the Cloudflare API.
4. The FastAPI application runs in a Cloudflare Container. It reads the PDF from R2,
   renders pages, stores page images in R2, and registers a job in Neon PostgreSQL.
5. The existing `yemeni-judiciary-intake` Worker sends page tasks to the existing
   `judiciary-intake-pages` Queue and dispatches each rendered page to the Cloudflare API Container for local Arabic Tesseract OCR.
6. The queue Worker posts the page PNG to the authenticated `/api/v1/internal/intake-jobs/ocr`
   endpoint. Tesseract runs inside the Cloudflare API Container and the endpoint persists
   extracted text and job state in Neon.
7. The browser polls the Cloudflare API for progress and extracted text.

**Vercel must never receive PDF bytes, page images, OCR work, or intake API requests.**
It is only the temporary static UI host in this migration phase.

## Cloudflare resources already present

- Account Workers subdomain: `albyysks`.
- Existing intake Worker: `yemeni-judiciary-intake`.
- Existing private R2 bucket: `yemeni-judiciary-files`.
- Existing queue: `judiciary-intake-pages`.
- No Workers AI binding is required by the intake Worker.

Do not create duplicate buckets or queues and do not replace the existing intake Worker.

## New API Worker and Container

The root `wrangler.jsonc` defines `yemeni-judiciary-api`. It builds the repository
Dockerfile into a Cloudflare Container, with a singleton Durable Object routing API
requests to FastAPI on port 8000. The initial instance is `standard-1` (4 GiB RAM).
The container needs outbound Internet access to Neon and the R2 S3 endpoint.

## API Worker secrets

Set these as encrypted secrets in the `yemeni-judiciary-api` Worker:

- `NEON_DATABASE_URL`
- `JWT_SECRET`
- `OWNER_PASSWORD`
- `JUDICIARY_R2_ACCESS_KEY_ID`
- `JUDICIARY_R2_SECRET_ACCESS_KEY`
- `JUDICIARY_R2_ENDPOINT`
- `INTAKE_QUEUE_TOKEN`

Optional:

- `OWNER_EMAIL`, `OWNER_USERNAME`
- `INTAKE_CALLBACK_TOKEN` (if set, it must match the token used by the intake Worker)
- `LLM_API_KEY`, `LLM_BASE_URL`

The queue Worker secret `INTAKE_QUEUE_TOKEN` must match the API Worker secret exactly.
Do not paste secret values into source files, pull requests, or chat.

## Existing intake Worker configuration

Set the existing `yemeni-judiciary-intake` Worker variable:

- `INTAKE_CALLBACK_URL=https://yemeni-judiciary-api.albyysks.workers.dev`

Its encrypted `INTAKE_QUEUE_TOKEN` must match the API Worker token. The Worker source
rejects callback hosts ending in `.vercel.app`.

## API Worker non-secret variables

The root Wrangler config sets:

- `APP_ENV=production`
- `CANONICAL_HOST=yemeni-judiciary-api.albyysks.workers.dev`
- `CORS_ALLOWED_ORIGINS` to the exact approved frontend origins
- `INTAKE_QUEUE_WORKER_URL=https://yemeni-judiciary-intake.albyysks.workers.dev`
- `JUDICIARY_R2_BUCKET=yemeni-judiciary-files`
- OCR and upload limits

Review the production and staging frontend origins before deployment. Never use wildcard
CORS with bearer-token access.

## Deployment and verification

1. Deploy the API Worker as a separate Cloudflare Worker. Do not change Vercel production
   routing yet.
2. Set the API Worker secrets and verify `/_cloudflare/health` and
   `/api/v1/health/ready`.
3. Verify Neon is connected, R2 is configured, and the SQL migration
   `011_intake_jobs.sql` is applied.
4. Set the existing intake Worker's `INTAKE_CALLBACK_URL` to the Cloudflare API hostname.
   Remove any Vercel callback URL or bypass secret from its active configuration.
5. Set the API base URL in the intake page to the Cloudflare API hostname.
6. Upload a scanned Arabic PDF. Confirm:
   - Browser upload PUT goes directly to R2.
   - API requests go to the Cloudflare API Worker.
   - PDF rendering and page-image storage occur inside Cloudflare.
   - Queue dispatches PNG pages to the Cloudflare API Container; Tesseract OCR runs there.
   - Job state and extracted text persist in Neon.
   - No request containing file bytes or OCR text is sent to Vercel.
7. Verify partial-page failures, retries, duplicate callbacks, job ownership isolation,
   and re-opening the intake page while a job is processing.

## Important limitations

- Cloudflare Containers require a Workers Paid plan and are billed while active.
- The initial API Container is a single instance; it is not yet a horizontally scaled OCR
  worker pool.
- The current legal reasoning provider configuration is separate from the Workers AI OCR
  binding. Do not claim that legal judgment generation is fully migrated until the legal
  LLM provider is configured and validated on Cloudflare.
- Do not remove the Vercel UI host until a separate static UI hosting decision is made.
