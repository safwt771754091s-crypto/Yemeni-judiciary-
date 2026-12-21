-- 011_intake_jobs.sql
-- Durable, owner-scoped state for asynchronous case-document intake.
-- This migration is additive: it does not alter or delete existing case data.

create table if not exists intake_jobs (
    id uuid primary key,
    owner_id text not null,
    status text not null default 'queued'
        check (status in ('queued', 'processing', 'finalizing', 'completed', 'failed')),
    idempotency_key text,
    request_payload jsonb not null default '{}'::jsonb,
    source_file_count integer not null default 0 check (source_file_count >= 0),
    total_pages integer not null default 0 check (total_pages >= 0),
    processed_pages integer not null default 0 check (processed_pages >= 0),
    failed_pages integer not null default 0 check (failed_pages >= 0),
    attempts integer not null default 0 check (attempts >= 0),
    lease_until timestamptz,
    heartbeat_at timestamptz,
    last_error text,
    result_json jsonb,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    started_at timestamptz,
    completed_at timestamptz,
    constraint intake_jobs_page_counts_valid
        check (processed_pages <= total_pages and failed_pages <= total_pages)
);

create unique index if not exists uq_intake_jobs_owner_idempotency
    on intake_jobs (owner_id, idempotency_key)
    where idempotency_key is not null;

create index if not exists idx_intake_jobs_owner_created
    on intake_jobs (owner_id, created_at desc);

create index if not exists idx_intake_jobs_status_lease
    on intake_jobs (status, lease_until)
    where status in ('queued', 'processing', 'finalizing');

create table if not exists intake_job_pages (
    job_id uuid not null references intake_jobs(id) on delete cascade,
    file_index integer not null check (file_index >= 0),
    page_index integer not null check (page_index >= 0),
    object_key text not null,
    status text not null default 'queued'
        check (status in ('queued', 'processing', 'completed', 'failed')),
    attempts integer not null default 0 check (attempts >= 0),
    extracted_text text,
    last_error text,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    completed_at timestamptz,
    primary key (job_id, file_index, page_index)
);

create index if not exists idx_intake_job_pages_status
    on intake_job_pages (job_id, status, file_index, page_index);

create index if not exists idx_intake_job_pages_object
    on intake_job_pages (object_key);

comment on table intake_jobs is
    'Durable asynchronous case-intake jobs; all reads must be scoped by owner_id.';
comment on table intake_job_pages is
    'Per-page OCR checkpoints for resumable case-intake processing.';
