# National Scope — Security and Release Gate

Status: audit/remediation branch only. No production data or deployment settings were changed.

## Non-negotiable preservation rules
- Do not modify or replace `app/data/corpus/yemeni_laws.json` or `app/static/legal-index.json` as part of access-control work.
- Do not rewrite, delete, or re-seed legal source documents.
- Do not run SQL migrations against production during this work.
- Do not change the production Vercel project, domain, environment variables, or deployment alias.
- Keep every code change on a feature branch and submit it through a pull request.

## Confirmed code-level finding to remediate
The current workspace service treats `session`, `memo`, `investigation`, and `charge` as portal-wide shared kinds. The workspace repository queries and mutations do not include a court scope. The workspace item schema/table currently has `case_id` but no `court_id`. As a result, the existing code does not demonstrate the same institutional isolation enforced by `app/core/case_access.py` for case records.

This is a release-blocking isolation risk. It must be fixed in code and proven by tests before a preview is described as safe for judicial data.

## Required remediation design
1. Derive the caller's institutional scope from the authenticated user record; never trust a client-supplied court identifier as authorization.
2. For case-linked workspace items, verify the linked case using `build_scope(user)` and `case_repository.get_case(..., scope=...)` before read, update, or delete.
3. For unlinked shared workspace items, persist an owning `court_id` and scope list, count, get, update, and delete operations to that court. A caller with no court assignment must not create or browse court-shared items.
4. Keep personal contracts and research notes private to their author, unless an explicit existing permission and policy says otherwise.
5. Treat legacy shared rows with unresolved court ownership as quarantined; do not guess their court or expose them across courts.
6. Ensure updates cannot move an item to another case/court by changing its linkage fields.
7. Add regression tests for two courts, linked and unlinked items, list/count/detail/update/delete, no-court users, personal items, and authorized platform-wide review.
8. Add an idempotent migration as a separate reviewed artifact. Do not execute it against production in this phase.

## Release acceptance gates
- Existing test suite passes.
- New cross-court isolation regression tests pass.
- Legal corpus and legal index hashes are unchanged.
- Migration is reviewed and tested against a disposable database snapshot.
- CI is green on the exact candidate commit.
- Vercel preview deployment is READY and smoke-tested without production data.
- Production promotion remains a separate, explicitly approved action.

## Required judicial workflow scenarios
- Civil: filing, assignment, hearing record, judgment draft/approval, appeal linkage.
- Commercial: parties, claims, documents, hearing and judgment.
- Criminal: prosecution file, investigation, evidence, referral, hearing and judgment.
- Juvenile: strict confidentiality and role-limited social reports.
- Enforcement: executable judgment, enforcement requests, notices, objections and execution outcomes.

A route existing is not proof that the workflow is complete. Each scenario needs an end-to-end test and a role/court access matrix.
