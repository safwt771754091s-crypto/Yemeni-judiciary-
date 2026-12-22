-- Production login protection and session revocation.

create table if not exists login_attempts (
    id uuid primary key default uuid_generate_v4(),
    username_key text not null,
    ip_address text,
    attempted_at timestamptz not null default now(),
    succeeded boolean not null default false
);

create index if not exists idx_login_attempts_username_time
    on login_attempts (username_key, attempted_at desc);

create table if not exists revoked_sessions (
    jti text primary key,
    expires_at timestamptz not null,
    revoked_at timestamptz not null default now()
);

create index if not exists idx_revoked_sessions_expiry
    on revoked_sessions (expires_at);
