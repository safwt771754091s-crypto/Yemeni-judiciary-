-- 010_workspace_court_isolation.sql
-- Scope shared workspace records to the authenticated user's court.
-- Legacy linked records inherit only the authoritative cases.court_id.
-- Unresolved records remain NULL and are not exposed court-wide.
alter table portal_workspace_items
    add column if not exists court_id uuid references courts(id) on delete set null;

update portal_workspace_items w
   set court_id = c.court_id
  from cases c
 where w.case_id = c.id
   and w.court_id is null
   and c.court_id is not null;

create index if not exists idx_portal_workspace_court_kind
    on portal_workspace_items (court_id, kind, status);

comment on column portal_workspace_items.court_id is
    'Owning court for shared workspace items; NULL remains owner-only until safely resolved';
