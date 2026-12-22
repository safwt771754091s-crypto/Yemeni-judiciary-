# Cloudflare API runtime — Yemeni Judiciary

## Purpose

This deployment target moves the FastAPI application, PDF parsing, Tesseract Arabic OCR,
and case-intake processing off Vercel. Cloudflare Worker is the public API edge and forwards
requests to a Cloudflare Container built from the repository's existing Dockerfile. The
container keeps the existing FastAPI routes and connects directly to Neon and private R2.

The browser must upload the binary directly to the presigned R2 URL. It must then send only
the object key and case metadata to this Cloudflare API. Never POST the file bytes to the
API and never send file bytes to a Vercel route.

## Cloudflare prerequisites

- Workers Paid plan with Containers enabled.
- R2 bucket: `yemeni-judiciary-files`, private.
- Neon PostgreSQL connection string.
- R2 S3 access key, secret, and endpoint for this bucket.
- Cloudflare Workers Builds connected to this repository, with the production branch
  configured to run `npx wrangler deploy`.

## Worker secrets

Set these as Worker secrets (not in Git):

- `NEON_DATABASE_URL`
- `JWT_SECRET`
- `OWNER_PASSWORD`
- `JUDICIARY_R2_ACCESS_KEY_ID`
- `JUDICIARY_R2_SECRET_ACCESS_KEY`
- `JUDICIARY_R2_ENDPOINT`

Optional secrets/vars:

- `OWNER_EMAIL`, `OWNER_USERNAME`
- `CORS_ALLOWED_ORIGINS` (comma-separated exact browser origins)
- `CANONICAL_HOST` (leave empty for the Cloudflare API hostname)
- `LLM_API_KEY`, `LLM_BASE_URL`

## Deployment

1. Connect a separate staging Worker to this branch first. Do not point production traffic
   at this branch and do not deploy it to the existing production Worker.
2. Configure the secrets above in the staging Worker.
3. Run `npx wrangler deploy --config wrangler.jsonc --env staging` only after a staging
   environment and its own Worker name have been explicitly configured.
4. Confirm `/_cloudflare/health` and `/api/v1/health/ready`.
5. Test an Arabic scanned PDF: browser PUT goes directly to R2; API receives only the R2
   object key; OCR runs inside the Cloudflare Container; extracted text and case metadata
   persist in Neon.
6. Inspect browser Network logs and Cloudflare logs to prove no binary request reaches
   Vercel. Only after this test should the frontend API base URL be switched to Cloudflare.

## Important implementation notes

- Cloudflare Containers are a paid Workers capability. The existing Dockerfile installs
  Tesseract Arabic and English packs and is reused without replacing the OCR engine.
- The container needs outbound networking for Neon and the R2 S3 endpoint.
- The singleton Durable Object is intentionally limited to one container instance in this
  first migration step. Scale-out and queue-backed jobs require a separate idempotent job
  design; do not scale OCR workers until job ownership and duplicate processing are tested.
- The current intake route reads R2 objects into memory and performs OCR synchronously.
  This is now inside Cloudflare, not Vercel, but durable asynchronous job processing and
  progress polling remain a follow-up phase.
- Do not remove Vercel yet. It may continue serving the current UI temporarily, but it
  must not receive case file bytes or perform API/OCR processing.
