# Neon Object Storage direct case intake

## Status

Design checkpoint only. This change does not provision a bucket, create Neon credentials, change database branches, or alter Vercel environment variables. The implementation must remain disabled until the production branch has a provisioned private bucket and branch-scoped S3 credentials.

## Why

The current `POST /api/v1/cases/intake` accepts multipart files and reads each `UploadFile` into the Vercel-hosted API process. This puts the file bytes through the function request-body limit, which can produce HTTP 413 before FastAPI executes. The UI's 25 MiB limit does not raise the hosting provider's request-body limit.

## Intended flow

1. An authenticated user requests an upload intent from the API, including the target case identifier (or an explicitly authorized new-case intake context), original filename, declared content type, and expected size.
2. The API validates the user's case scope using the existing case-access rules. A caller must not be able to choose an arbitrary user ID, bucket, object key, or storage endpoint.
3. The API generates a random, non-guessable object key under a server-controlled namespace and returns a short-lived presigned PUT URL for a **private** bucket. The S3 credentials and endpoint stay server-side.
4. The browser uploads the bytes directly to Neon Object Storage. The browser must send only the headers included in the signed request.
5. The browser submits the opaque upload-intent ID to the API. The API loads the intent from durable storage, verifies ownership, expiry, case scope, object key, declared size and actual object metadata, then reads the object server-side for content signature/type validation and extraction.
6. The existing document extraction, classification, evidence assembly and pipeline run only after those checks. OCR output remains untrusted and subject to human review; it must never itself authorize a judgment.
7. The database stores the object key and metadata, not the file bytes. Private downloads are served through short-lived, authorization-checked presigned GET URLs.

## Security requirements

- Private bucket only; no public-read bucket for pleadings or evidence.
- S3 credentials, endpoint and bucket name are read only by the backend from environment configuration.
- Upload-intent records are durable and bind a random ID to the authenticated user, case, object key, expected size, allowed content type, expiry and one-time state.
- Re-check case permissions when creating the intent and when finalizing/reading it. Never trust client-supplied owner or case access claims.
- Enforce per-file and aggregate limits before issuing an intent and again against actual object size after upload.
- Allow-list supported extensions and MIME types, but also inspect file signatures; never trust browser MIME headers alone.
- Generate object keys server-side; normalize and discard path components from filenames. Never use the original filename as an object key.
- Prevent replay, cross-user/cross-case object substitution, overwrite, and cross-branch credential reuse.
- Use short URL expiry, least-privilege branch credentials, TLS, and safe structured logs that exclude signed URLs, secrets, document text and case-identifying data.
- Add cleanup for expired/unfinalized uploads only after a retention policy is agreed; do not automatically delete case evidence.
- Keep the existing multipart path temporarily for compatibility, but apply an explicit request-size guard and retire it only after the direct-upload path is verified.

## Neon branch behavior

Neon Object Storage is branch-scoped. The production branch and each preview branch have isolated storage state and credentials. The application must never point a preview deployment at production storage credentials. Bucket provisioning and credential generation are infrastructure operations and are intentionally outside this PR until the exact project region and target branch are confirmed.

The repository's Neon Object Storage skill lists supported regions as `aws-us-east-1`, `aws-us-east-2`, `aws-eu-central-1`, and `aws-ap-southeast-1`. The dashboard label “AWS US East” is not sufficiently precise to choose between the two US East regions.

## Implementation sequence

1. Confirm the exact Neon region and confirm the production branch's storage endpoint/bucket state in Neon.
2. Add backend-only storage settings and an S3 client configured with path-style addressing.
3. Add a durable upload-intent table and migration, including owner/case binding, expiry and one-time finalization state.
4. Add authenticated create-intent, finalize-intent and authorized download endpoints.
5. Update the intake UI to upload directly and then submit the intent ID; preserve text-only intake.
6. Add tests for authorization, expired/replayed intents, object substitution, size/type/signature validation, storage outages, and cross-branch isolation.
7. Run unit/integration tests and a non-production upload round-trip before considering production rollout.

## Acceptance criteria

- Files larger than Vercel's function body limit can be uploaded without sending bytes through the function.
- An unauthenticated user cannot create or finalize an upload.
- A user cannot attach, read, replace or finalize another user's file or a file outside their case scope.
- Oversized, expired, replayed, wrong-type and mismatched objects are rejected.
- Storage outage returns a safe actionable error and does not create a case or judgment from an unverified upload.
- Existing text-only intake and current multipart tests remain passing.
- No production bucket, credential, database schema, branch, Vercel setting or deployment is modified by this PR.
