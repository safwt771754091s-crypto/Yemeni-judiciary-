# Yemeni Judiciary Agent Squad — Architecture Baseline

## Status

This document describes the target architecture and the first code foundation. The
registry in `app/services/agent_squad.py` is **not** proof that eight autonomous
agents are deployed. It makes roles, inputs, outputs, permissions, and workflow
gates explicit so implementation can be tested incrementally.

## Eight specialist roles

1. **Chief judicial orchestrator** — owns the workflow state machine, dispatches
   registered tasks, correlates outputs, and blocks progression when a gate fails.
2. **Document intake** — validates file type, size, content signature, malware
   scan result, hashes, and attachment manifest.
3. **Arabic OCR** — renders PDF pages, runs local OCR, preserves page boundaries,
   records engine/version/confidence, and marks uncertain text as unreadable.
4. **Case structuring** — extracts parties, capacities, facts, claims, defences,
   dates, amounts, and evidence references with page/line provenance.
5. **Yemeni law classifier** — proposes case type, court/jurisdiction candidates,
   applicable law families, confidence, and reasons.
6. **Legal research** — retrieves legislation and verified judicial sources,
   retaining source IDs, article numbers, version/effective-date metadata.
7. **Evidence analyst** — builds a claim/evidence/response matrix and flags
   contradictions and missing proof without making a binding finding.
8. **Judgment drafter and auditor** — drafts a non-binding judgment from verified
   facts and sources, then checks citations, consistency, omitted issues, and
   mandatory human-review items.

## Workflow contract

`intake -> OCR -> structure -> classify -> research -> evidence -> draft/audit`

The registry expresses dependencies. The future orchestrator must persist each
stage's state and output, support retries with idempotency keys, and resume after
worker restarts. A long OCR job must not run inside the Vercel request lifecycle.

## Local-first runtime

The repository already contains two OCR implementations:

- `services/ocr`: Tesseract Arabic/English worker.
- `services/local-ai`: Nuqta Arabic OCR through Ollama, with Tesseract fallback.

The local compose overlay configures the API to call the OCR worker over the
private Docker network and points the LLM adapter at local Ollama. This is a
self-hosted runtime path; it is not automatically available to a Vercel
serverless deployment. The Nuqta model must also be pulled into Ollama before
the model-specific path is ready.

The next implementation must verify the worker by an authenticated end-to-end
page transcription, not merely by checking that a URL or API key is configured.

## Durable job architecture required for production

1. API validates the request and stores the original document in private object
   storage; it creates a durable job record and returns `202 + job_id`.
2. A persistent worker claims the job with a lease and idempotency key.
3. The worker renders and processes pages with bounded concurrency and a
   wall-clock budget; each page has queued/running/succeeded/failed status.
4. Text, engine metadata, page status, and error codes are persisted. Source
   documents are never written to logs.
5. The browser polls a job-status endpoint and displays page-level progress.
6. The orchestrator advances only when extraction and quality gates pass.
7. Failed pages can be retried without repeating successful pages or duplicating
   case records.

Do not use in-process background tasks or in-memory job dictionaries as the
durable queue: serverless instances can freeze or disappear.

## Model independence

The local stack must be able to run OCR and legal reasoning without Gemini,
Claude, or another hosted model. Provider adapters may remain optional, but
local-first operation must be the default on the self-hosted deployment. The
system must report whether each local model is downloaded and responding.
Hash embeddings are not semantic model embeddings and must not be represented
as equivalent to a trained embedding model.

## Permission model

- OCR/intake agents: access only the uploaded files assigned to the current job.
- Structuring/classification/research/evidence agents: read only the case-job
  context and approved legal corpus; no direct case-record mutation.
- Drafter/auditor: produce draft artifacts only; no signature, publication,
  enforceable order, or automatic adoption.
- Orchestrator: dispatch allowlisted tools only; no arbitrary shell, SQL, network
  destinations, or dynamic code execution.
- Human judge: retains decisions on disputed facts, evidentiary weight,
  jurisdiction where contested, and every judgment adoption/signature.
- Production deployment, schema migration, credential changes, and deletion
  require separate explicit human approval.

## Acceptance tests before enabling autonomous execution

- A synthetic scanned Arabic PDF is read page by page with a known expected
  transcription; the test records character error rate and page-level failures.
- A mixed PDF preserves native text pages and OCRs scanned pages.
- The same file succeeds with hosted LLM keys absent and outbound provider access
  blocked.
- Killing/restarting the worker does not lose job state or completed pages.
- Repeated submission with the same idempotency key does not duplicate a case.
- A worker cannot access another user's documents or arbitrary URLs.
- Legal citations are checked against the approved corpus and source version.
- Drafts with missing facts, unresolved contradictions, or weak OCR are held for
  human review and never auto-approved.
