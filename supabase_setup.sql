-- Run once in a dedicated Supabase Free project. No public client access.
create table if not exists public.tbm_snapshot (
  id integer primary key check (id = 1),
  revision bigint not null default 0 check (revision >= 0),
  payload text,
  check ((revision = 0 and payload is null) or (revision > 0 and payload is not null))
);
alter table public.tbm_snapshot enable row level security;
revoke all on table public.tbm_snapshot from anon, authenticated, public, service_role;
grant select, update on table public.tbm_snapshot to service_role;
insert into public.tbm_snapshot(id) values (1) on conflict (id) do nothing;
