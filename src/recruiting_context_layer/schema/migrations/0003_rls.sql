-- 0003: row-level security, from day one (M1 spec).
--
-- Three roles:
--   admin          — everything, every table.
--   recruiter      — read everything; write the business tables; the audit
--                    log is append-only (insert allowed, update/delete not).
--                    No role may delete business rows except admin.
--   agent_readonly — SELECT only, every table. No insert/update/delete
--                    policy exists for this role, so writes are refused at
--                    the database (the M5 OFF state, proven by tests).
--
-- In Supabase these roles are mapped from auth claims; here they are plain
-- roles so the policies are testable on bare Postgres with SET ROLE.
--
-- Policies are written out explicitly per table (no generation loops) so the
-- security contract is reviewable at a glance and statically testable.

do $$
begin
    if not exists (select 1 from pg_roles where rolname = 'admin') then
        create role admin nologin;
    end if;
    if not exists (select 1 from pg_roles where rolname = 'recruiter') then
        create role recruiter nologin;
    end if;
    if not exists (select 1 from pg_roles where rolname = 'agent_readonly') then
        create role agent_readonly nologin;
    end if;
end
$$;

grant usage on schema public to admin, recruiter, agent_readonly;

-- FORCE: even the table owner is subject to the policies (superusers keep
-- bypassing RLS by design, which is what the seed/test harness uses).
alter table companies    enable row level security;  alter table companies    force row level security;
alter table people       enable row level security;  alter table people       force row level security;
alter table person_redirects enable row level security;  alter table person_redirects force row level security;
alter table identities   enable row level security;  alter table identities   force row level security;
alter table searches     enable row level security;  alter table searches     force row level security;
alter table interactions enable row level security;  alter table interactions force row level security;
alter table documents    enable row level security;  alter table documents    force row level security;
alter table chunks       enable row level security;  alter table chunks       force row level security;
alter table extractions  enable row level security;  alter table extractions  force row level security;
alter table scores       enable row level security;  alter table scores       force row level security;
alter table outcomes     enable row level security;  alter table outcomes     force row level security;
alter table audit_log    enable row level security;  alter table audit_log    force row level security;

-- --------------------------------------------------------------------- admin
-- Full access, every table.
create policy admin_all on companies    for all to admin using (true) with check (true);
create policy admin_all on people       for all to admin using (true) with check (true);
create policy admin_all on person_redirects for all to admin using (true) with check (true);
create policy admin_all on identities   for all to admin using (true) with check (true);
create policy admin_all on searches     for all to admin using (true) with check (true);
create policy admin_all on interactions for all to admin using (true) with check (true);
create policy admin_all on documents    for all to admin using (true) with check (true);
create policy admin_all on chunks       for all to admin using (true) with check (true);
create policy admin_all on extractions  for all to admin using (true) with check (true);
create policy admin_all on scores       for all to admin using (true) with check (true);
create policy admin_all on outcomes     for all to admin using (true) with check (true);
create policy admin_all on audit_log    for all to admin using (true) with check (true);

-- ----------------------------------------------------------------- recruiter
-- Read everything; write the business tables; audit_log is insert-only;
-- no delete policy exists for this role on any table.
create policy recruiter_select on companies    for select to recruiter using (true);
create policy recruiter_insert on companies    for insert to recruiter with check (true);
create policy recruiter_update on companies    for update to recruiter using (true) with check (true);

create policy recruiter_select on people       for select to recruiter using (true);
create policy recruiter_insert on people       for insert to recruiter with check (true);
create policy recruiter_update on people       for update to recruiter using (true) with check (true);

-- person_redirects: merges are admin/system actions; recruiter and agents read only.
create policy recruiter_select on person_redirects for select to recruiter using (true);

create policy recruiter_select on identities   for select to recruiter using (true);
create policy recruiter_insert on identities   for insert to recruiter with check (true);
create policy recruiter_update on identities   for update to recruiter using (true) with check (true);

create policy recruiter_select on searches     for select to recruiter using (true);
create policy recruiter_insert on searches     for insert to recruiter with check (true);
create policy recruiter_update on searches     for update to recruiter using (true) with check (true);

create policy recruiter_select on interactions for select to recruiter using (true);
create policy recruiter_insert on interactions for insert to recruiter with check (true);
create policy recruiter_update on interactions for update to recruiter using (true) with check (true);

create policy recruiter_select on documents    for select to recruiter using (true);
create policy recruiter_insert on documents    for insert to recruiter with check (true);
create policy recruiter_update on documents    for update to recruiter using (true) with check (true);

create policy recruiter_select on chunks       for select to recruiter using (true);
create policy recruiter_insert on chunks       for insert to recruiter with check (true);
create policy recruiter_update on chunks       for update to recruiter using (true) with check (true);

create policy recruiter_select on extractions  for select to recruiter using (true);
create policy recruiter_insert on extractions  for insert to recruiter with check (true);
create policy recruiter_update on extractions  for update to recruiter using (true) with check (true);

create policy recruiter_select on scores       for select to recruiter using (true);
create policy recruiter_insert on scores       for insert to recruiter with check (true);
create policy recruiter_update on scores       for update to recruiter using (true) with check (true);

create policy recruiter_select on outcomes     for select to recruiter using (true);
create policy recruiter_insert on outcomes     for insert to recruiter with check (true);
create policy recruiter_update on outcomes     for update to recruiter using (true) with check (true);

-- audit_log: select and insert only. No update/delete policy exists, and the
-- grant below removes update/insert-then-update rights at the table level.
create policy recruiter_select on audit_log for select to recruiter using (true);
create policy recruiter_insert on audit_log for insert to recruiter with check (true);

-- ------------------------------------------------------------ agent_readonly
-- SELECT only. There is deliberately NO insert/update/delete policy for this
-- role on any table: writes are refused at the database.
create policy agent_readonly_select on companies    for select to agent_readonly using (true);
create policy agent_readonly_select on people       for select to agent_readonly using (true);
create policy agent_readonly_select on person_redirects for select to agent_readonly using (true);
create policy agent_readonly_select on identities   for select to agent_readonly using (true);
create policy agent_readonly_select on searches     for select to agent_readonly using (true);
create policy agent_readonly_select on interactions for select to agent_readonly using (true);
create policy agent_readonly_select on documents    for select to agent_readonly using (true);
create policy agent_readonly_select on chunks       for select to agent_readonly using (true);
create policy agent_readonly_select on extractions  for select to agent_readonly using (true);
create policy agent_readonly_select on scores       for select to agent_readonly using (true);
create policy agent_readonly_select on outcomes     for select to agent_readonly using (true);
create policy agent_readonly_select on audit_log    for select to agent_readonly using (true);

-- ------------------------------------------------------------------- grants
-- Grants and policies both apply; the policies are the backstop that keeps
-- things safe even where a grant is broader than it needs to be.
grant all on all tables in schema public to admin;
grant usage, select on all sequences in schema public to admin;

grant select on all tables in schema public to recruiter;
grant insert, update on all tables in schema public to recruiter;
revoke update, insert on audit_log from recruiter;
grant insert on audit_log to recruiter;
grant usage, select on all sequences in schema public to recruiter;

grant select on all tables in schema public to agent_readonly;