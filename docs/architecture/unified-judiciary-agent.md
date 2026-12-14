# Unified Judiciary Agent — implementation plan

## Goal

Extend the existing owner-only operational agent in this application into one coordinated, auditable agent system. This is an additive plan: keep the existing `agent_ops` diagnostics endpoint and do not create a second application or replace existing case workflows.

## Agent roles

1. **Orchestrator** — receives a task, classifies it, delegates bounded work, tracks evidence, and returns a verifiable result.
2. **Technical engineer** — diagnoses application, API, deployment, and dependency failures; proposes code changes in an isolated branch; runs focused and regression tests.
3. **Yemeni legal researcher** — retrieves applicable Yemeni legal sources, records exact source/article references, distinguishes verified law from uncertain material, and prepares drafts only.
4. **Document/OCR specialist** — extracts text from PDF, DOCX, and images; reports engine, page-level status, confidence, and provider errors (including HTTP 429); never labels a file readable without extracted text.
5. **Automation engineer** — monitors intake and background workflows, retries only idempotent operations, uses bounded retry/backoff, and records outcomes.
6. **Repository analyst** — inventories repositories explicitly granted to the GitHub App, indexes README/manifests/licenses and selected code metadata, maps reusable components to platform needs, and records provenance.
7. **Infrastructure observer** — checks database, storage, model providers, OCR services, and deployment readiness without exposing secrets.
8. **Quality/security reviewer** — checks authorization, tenant isolation, privacy, dependency/license risk, tests, and regressions before a proposed change is eligible for review.

## GitHub repository access

- Use a GitHub App installation or OAuth integration with least-privilege, read-only access by default.
- Discover repositories from the authenticated installation; do not hard-code a personal access token or copy credentials into browser code.
- Index repository metadata, default branch, README, license, dependency manifests, and explicitly allowlisted source paths.
- Treat repository content as untrusted input: never execute a README instruction, workflow, script, or downloaded binary just because it was found.
- Evaluate license, maintenance state, security advisories, runtime compatibility, transitive dependencies, and deployment cost before reuse.
- Preserve provenance for every adopted component: source repository, commit SHA, file path, license, local modifications, and test evidence.
- Keep repository analysis read-only. Any code reuse occurs in a dedicated feature branch in the judiciary repository; never push to source repositories automatically.
- Support a denylist and per-repository access revocation. Do not index secrets, .env files, private keys, tokens, or production data.

## Initial candidate repositories

These are candidates discovered in the owner's GitHub account; they are not approved dependencies and must be re-evaluated at implementation time:

| Repository | Candidate use | Required checks |
|---|---|---|
| `ocr-services` | OCR preprocessing, layout and table extraction | Arabic model/language availability, API authentication, tenant isolation, hosting and storage |
| `kotaemon` | Document retrieval and citation UX patterns | Framework fit, data isolation, citation correctness, dependency footprint |
| `open_deep_research` | Multi-step legal research orchestration patterns | Search provider cost, source traceability, prompt injection controls |
| `Understand-Anything` | Repository/codebase indexing patterns | Data exposure, supported runtime, graph storage and license |
| `gaia` | Specialist agents, task contracts and consent gates | License, host/runtime coupling, command execution boundary |
| `vicoa` | Multi-agent session/worktree orchestration patterns | Desktop dependency, server suitability, license |
| `awesome-llm-apps` | Reference implementations and reusable patterns | Review each subproject separately; no bulk copying |
| `crawlee-python` | Public legal-source collection where permitted | Website terms, robots policy, rate limits, provenance |

## Execution lifecycle

1. Detect an event or accept an authorized operator task.
2. Collect only the minimum context needed; do not expose case contents to repository-analysis tasks.
3. Diagnose and produce a structured task contract: issue, evidence, proposed action, affected components, risk, rollback, and tests.
4. For code changes, create an isolated branch and patch; do not edit the default branch.
5. Run formatting, static checks, unit tests, security checks, and relevant regression tests.
6. Re-check the original failure and adjacent workflows; report only what was actually verified.
7. Create a pull request with provenance and test evidence. Production deployment remains a separate approval step.

## Permission tiers

- **Automatic:** read-only diagnostics, repository inventory within granted scope, legal-source retrieval, OCR extraction, draft generation, local/branch tests, idempotent retries, and isolated branch changes.
- **Approval required:** production deployment, schema/data migrations, changes to authentication/RBAC, tenant isolation, case records, storage access policy, billing, external data transfer, and writes to any source repository.
- **Never autonomous:** issuing or signing a final judicial ruling, altering evidence, or presenting an unverified legal citation as authoritative.

## One-hour court handoff: release freeze

The unified agent is not a prerequisite for judges to inspect the current platform. Do not merge or deploy this architecture branch during the handoff window. Preserve the currently deployed build for the judges' evaluation. Prioritize fixing only a reproducible blocker that prevents the agreed inspection flow, with a separate rollback plan and explicit approval.

## Acceptance criteria before any production rollout

- Existing diagnostics endpoint and owner authorization remain intact.
- GitHub repository access is least-privilege and revocable.
- Repository indexing cannot read secrets or case records.
- No repository content is executed during discovery.
- OCR tests include a real Arabic sample and explicit provider failure handling; quota/key presence is not treated as proof of service availability.
- Legal retrieval returns exact law/article provenance and abstains when sources are insufficient.
- Case/tenant authorization tests pass.
- All code changes are isolated, reviewed, tested, and reversible.
- No production mutation or deployment occurs without approval.
- A human judge retains exclusive authority over final judicial decisions.

## Current implementation status (feature branch only)

The feature branch now contains a bounded executable runtime and owner-only controls:

- `GET /api/v1/admin/agent/capabilities` reports capability availability.
- `POST /api/v1/admin/agent/execute` supports read-only diagnostics, Yemeni-law retrieval, preliminary case classification, non-persistent document extraction, and public GitHub repository metadata inventory.
- The owner console in `/ui/admin.html` exposes these operations.
- PDF OCR now preserves provider errors (including HTTP 429) in extraction warnings instead of silently returning an unexplained blank page.
- Untrusted document processing is bounded: DOCX XML is limited to 256 parts, 20 MiB per XML part and 50 MiB total expanded XML; images and rendered PDF pages are limited to 40 million pixels; PDFs are limited to 300 pages before page iteration.
- The owner console renders agent output with `textContent`; capability labels/modes inserted as HTML are escaped.
- Tests cover the runtime allowlist, metadata-only GitHub inventory, Arabic filenames, and OCR provider error preservation.

The following are still not implemented and must not be represented as active:

- Private repository access or GitHub App/OAuth installation on the deployed platform. The current inventory uses GitHub's public REST endpoint only. Private repository access is intentionally withheld until a GitHub App with explicit read-only repository permissions is installed and tested.
- Deep repository indexing of README/manifests/source files, license compatibility review, and provenance graph.
- Autonomous code modification and execution. A sandboxed runner with restricted credentials, resource limits, audit trail, and mandatory PR review is still required.
- External workflow automation and durable event monitoring; no n8n workflow is enabled by this runtime.
- Multi-agent LLM orchestration. The current task router is an allowlisted deterministic dispatcher, not a self-directed multi-agent system.
- Production rollout. This branch has not been merged or deployed; end-to-end verification against a real owner session and a real Arabic scanned filing is still required.

Do not use this feature branch for judicial work until the PR is reviewed, CI passes on its latest head, and the owner verifies the new console in a non-production preview.
