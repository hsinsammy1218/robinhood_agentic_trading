begin;
set local lock_timeout='5s';
create unique index if not exists penny99_day_key on public.audit_events(run_id) where source='penny99' and environment='dry_run';
create or replace view public.penny99_daily with (security_invoker=true) as
with snapshots as (
select (envelope->>'date')::date as session_date, timestamp_utc as recorded_at,environment,
(envelope->>'equity')::numeric as equity,(envelope->>'cash')::numeric as cash,
(envelope->>'drawdown')::numeric as dd, (envelope->>'scanned')::int as scanned,
(envelope->>'skipped')::int as skipped, envelope->'positions' as positions,envelope->'pending' as pending,
envelope->'fills' as fills,envelope->'issues' as issues, (envelope->>'closed')::int as closed,(envelope->>'wins')::int as wins
from public.audit_events where source='penny99' and environment='dry_run' and event_type='paper_close')
select session_date,round(equity,2) as equity,round(cash,2) as cash,round(equity-lag(equity,1,99) over w,2) as daily_pnl,
round(equity-99,2) as total_pnl,round(100*(equity/99-1),3) as return_pct,round(dd,3) as drawdown_pct,
round(min(dd) over w,3) as max_dd_pct,scanned,skipped, sum(closed) over w as closed_trades,
round(100.0*(sum(wins) over w)/nullif(sum(closed) over w,0),1) as win_pct,positions,pending,fills,issues,environment,recorded_at
from snapshots window w as (order by session_date);
revoke all on public.penny99_daily from public,anon,authenticated;
commit;
