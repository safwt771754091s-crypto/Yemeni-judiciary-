-- 011_intake_jobs.sql
-- Durable metadata for future asynchronous intake processing.
-- This migration intentionally creates no worker, queue, bucket, or file data.
create table if not exists intake_jobs (
    id uuid primary key,
    owner_id uuid not null,
    status text not null default 'queued'
        check (status in ('queued', 'running', 'succeeded', 'partial', 'failed', 'cancelled')),
    file_count integer not null check (file_count between 1 and 10),
    completed_files integer not null default 0
        check (completed_files >= 0 and completed_files <= file_count),
    current_file integer,
    current_page integer,
    total_pages integer,
    attempts integer not null default 0 check (attempts >= 0),
    object_keys text[] not null,
    metadata jsonb not null default '{}'::jsonb,
    result jsonb,
    error_code text,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    started_at timestamptz,
    finished_at timestamptz
);

create index if not exists idx_intake_jobs_owner_created
    on intake_jobs (owner_id, created_at desc);

create index if not exists idx_intake_jobs_queue
    on intake_jobs (created_at)
    where status = 'queued';

comment on table intake_jobs is
    'Private intake processing ledger. A durable worker and object storage must be configured before accepting queued jobs.';
