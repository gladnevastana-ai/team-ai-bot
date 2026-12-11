-- Optional TBM 2.8.3 recovery archive. Does NOT change public.tbm_snapshot.
-- Run in SQL Editor of the same private Supabase project. Maximum 8 encrypted branches.
create table if not exists public.tbm_snapshot_recovery (
  slot smallint primary key check (slot between 1 and 8),
  base_revision bigint not null check (base_revision >= 0),
  digest text not null unique check (digest ~ '^[0-9a-f]{64}$'),
  payload text not null check (length(payload) between 1 and 12000000),
  created_at timestamptz not null default now()
);
alter table public.tbm_snapshot_recovery enable row level security;
revoke all on table public.tbm_snapshot_recovery from anon, authenticated, public, service_role;
grant select, insert on table public.tbm_snapshot_recovery to service_role;
-- No UPDATE or DELETE privileges for the bot. Administrator may export and clear
-- selected archived rows manually AFTER preserving them. Never reset tbm_snapshot.
