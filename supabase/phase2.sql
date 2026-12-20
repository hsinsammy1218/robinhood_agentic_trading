-- One-time migration for the algotrading project, after audit_events.sql.
begin;
set local lock_timeout = '5s';
revoke all on public.audit_events from public, anon, authenticated;
revoke all on sequence public.audit_events_id_seq from public, anon, authenticated;
create policy bot_position_state_authenticated_read on public.bot_position_state
  for select to authenticated using (true);
drop policy bot_position_state_authenticated_all on public.bot_position_state;
create policy bot_trade_log_authenticated_read on public.bot_trade_log
  for select to authenticated using (true);
drop policy bot_trade_log_authenticated_all on public.bot_trade_log;
create role rh_dry_audit login noinherit nosuperuser nocreatedb nocreaterole
  noreplication nobypassrls connection limit 3;
grant usage on schema public to rh_dry_audit;
grant insert on public.audit_events to rh_dry_audit;
grant usage on sequence public.audit_events_id_seq to rh_dry_audit;
create policy rh_dry_insert on public.audit_events for insert to rh_dry_audit
  with check (environment = 'dry_run');
commit;
