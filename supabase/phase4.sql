begin;
set local lock_timeout='5s';
create unique index if not exists phase4_session_key on public.audit_events(run_id)
  where source='phase4' and environment='dry_run';
create or replace view public.paper_daily with (security_invoker=true) as
select a.timestamp_utc as recorded_at, a.run_id, a.environment, a.event_type,
  (a.envelope->>'session')::date as session_date, p.key as portfolio,
  p.value->>'strategy' as strategy, (p.value->>'equity')::numeric as equity,
  (p.value->>'cash')::numeric as cash, (p.value->>'pnl')::numeric as pnl,
  (p.value->>'return_pct')::numeric as return_pct,
  (p.value->>'drawdown_pct')::numeric as drawdown_pct,
  (p.value->>'max_dd_pct')::numeric as max_dd_pct, p.value->>'symbol' as symbol,
  p.value->>'next_action' as next_action, p.value->'fills' as fills, p.value as details
from public.audit_events a cross join lateral jsonb_each(a.envelope->'portfolios') p
where a.source='phase4' and a.environment='dry_run';
create or replace view public.paper_latest with (security_invoker=true) as
select distinct on (portfolio) * from public.paper_daily
order by portfolio,session_date desc,recorded_at desc;
revoke all on public.paper_daily,public.paper_latest from public,anon,authenticated;
commit;
