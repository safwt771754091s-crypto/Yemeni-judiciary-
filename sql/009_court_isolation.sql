-- =============================================================================
-- 009_court_isolation.sql — institutional case isolation (عزل القضايا بالمحكمة)
--
-- Before this migration a case file was scoped only by ``created_by``: a user
-- saw the files they owned or were assigned, and every administrator saw all of
-- them. ``court_name`` was free text stored for display, so there was no column
-- a query could filter on to separate one court's files from another's.
--
-- This adds the missing institutional dimension:
--   * ``courts``          a registry of courts, so "المحكمة الابتدائية - صنعاء"
--                         is one row rather than three spellings of a string.
--   * ``platform_users.court_id``  the court a user belongs to.
--   * ``cases.court_id``           the court that owns a case file.
--   * ``cases.visibility``         'court' | 'quarantine'.
--
-- Legacy rows are NOT assigned to a court. The migration cannot know which court
-- handled a file written before the column existed, and guessing would disclose
-- one court's file to another. They are moved to the quarantine scope instead:
-- invisible to every court, reachable only through the explicit
-- ``cases.review_quarantine`` permission, and left otherwise untouched. Nothing
-- is deleted.
--
-- Idempotent: safe to re-run on an existing database.
-- =============================================================================

-- ---------------------------------------------------------------------------
-- courts — the court registry (سجل المحاكم)
-- ---------------------------------------------------------------------------
create table if not exists courts (
    id           uuid primary key default uuid_generate_v4(),
    -- Stable machine key, e.g. 'sanaa_primary'. Used by scripts and imports.
    code         text not null unique,
    -- The canonical Arabic name. Unique so one court cannot be entered twice
    -- under two spellings; comparisons still normalise before matching.
    name_ar      text not null unique,
    governorate  text,
    -- درجة المحكمة: ابتدائية | استئناف | عليا | متخصصة
    level        text not null default 'ابتدائية',
    parent_id    uuid references courts(id) on delete set null,
    is_active    boolean not null default true,
    created_at   timestamptz not null default now(),
    updated_at   timestamptz not null default now()
);

create index if not exists courts_level_idx on courts (level);
create index if not exists courts_governorate_idx on courts (governorate);

drop trigger if exists trg_courts_updated on courts;
create trigger trg_courts_updated
    before update on courts
    for each row execute function set_updated_at();

-- ---------------------------------------------------------------------------
-- platform_users.court_id — the court a user belongs to
-- ---------------------------------------------------------------------------
-- Nullable: an account created before this migration has no court, and a
-- platform operator (owner) is deliberately not tied to one. A user with no
-- court reaches only the cases they own or are assigned, never a court's files.
alter table platform_users
    add column if not exists court_id uuid references courts(id) on delete set null;

create index if not exists idx_platform_users_court on platform_users (court_id);

-- ---------------------------------------------------------------------------
-- cases.court_id — the court that owns the file
-- ---------------------------------------------------------------------------
-- 'court'      : scoped to the court in court_id.
-- 'quarantine' : reachable only through cases.review_quarantine.
--
-- The two columns are added and the legacy rows quarantined inside one block
-- that runs only when court_id is genuinely new. A re-run therefore changes
-- nothing: without the guard, a second manual run would quarantine every case
-- written since the first one, because those rows legitimately carry no court
-- when their author has no court assignment.
do $$
declare
    first_application boolean;
    legacy_count integer;
begin
    first_application := not exists (
        select 1 from information_schema.columns
         where table_schema = 'public'
           and table_name = 'cases'
           and column_name = 'court_id'
    );

    alter table cases
        add column if not exists court_id uuid references courts(id) on delete set null;

    -- Default 'court' is still fail-closed: a row with a null court_id matches no
    -- court, so it stays reachable only by its owner until a court is assigned.
    alter table cases
        add column if not exists visibility text not null default 'court';

    if not exists (
        select 1 from pg_constraint where conname = 'cases_visibility_check'
    ) then
        alter table cases
            add constraint cases_visibility_check
            check (visibility in ('court', 'quarantine'));
    end if;

    -- A court-visible row without a court would be unreachable by every court
    -- while still looking live, so the two columns must agree. Quarantine is
    -- exactly "no court recorded"; 'court' requires one.
    if first_application then
        -- The migration cannot know which court handled a file written before the
        -- column existed, and guessing would disclose one court's file to another.
        -- Quarantine is the safe holding area: review-only, nothing deleted.
        update cases set visibility = 'quarantine' where court_id is null;
        get diagnostics legacy_count = row_count;
        raise notice 'court isolation: quarantined % legacy case(s)', legacy_count;
    else
        -- A row that claims to be court-visible but carries no court is already
        -- unreachable; recording that fact keeps the invariant below true without
        -- changing who can read anything.
        update cases set visibility = 'quarantine'
         where court_id is null and visibility = 'court';
    end if;

    if not exists (
        select 1 from pg_constraint where conname = 'cases_court_visibility_check'
    ) then
        alter table cases
            add constraint cases_court_visibility_check
            check (
                (visibility = 'quarantine' and court_id is null)
                or (visibility = 'court' and court_id is not null)
            );
    end if;
end$$;

create index if not exists cases_court_id_idx   on cases (court_id);
create index if not exists cases_visibility_idx on cases (visibility);

-- ---------------------------------------------------------------------------
-- Record why the quarantine exists, for whoever reviews it later
-- ---------------------------------------------------------------------------
comment on column cases.visibility is
    'court = scoped to cases.court_id; quarantine = legacy/unresolved court, review-only';
comment on column cases.court_id is
    'Owning court. NULL means the court was never resolved: review-only, never court-wide';
