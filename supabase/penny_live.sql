-- Apply once. Replace REPORT_KEY_SHA256 with the SHA-256 hex digest of
-- the reporter's random key. Never put the key itself in the editor.
begin;
set local lock_timeout='5s';
create schema penny_live;
revoke all on schema penny_live from public,anon,authenticated;
create table penny_live.events(
 id text primary key, recorded_at timestamptz not null default clock_timestamp(),
 kind text not null check(kind in ('order','close','status')), day date not null,
 payload jsonb not null check ((payload->>'environment') is not distinct from 'live'));
alter table penny_live.events enable row level security;
revoke all on penny_live.events from public,anon,authenticated;
grant usage on schema penny_live to rh_dry_audit;
grant insert(id,kind,day,payload) on penny_live.events to rh_dry_audit;
create policy live_insert on penny_live.events for insert to rh_dry_audit
 with check (encode(sha256(convert_to(current_setting('penny.report_key',true),'UTF8')),'hex')='REPORT_KEY_SHA256');
create view penny_live.trades with(security_invoker=true) as
 select distinct on (payload->>'ref') day, payload->>'symbol' symbol,payload->>'side' side,
 payload->>'state' state,(payload->>'qty')::int requested,(payload->>'filled')::numeric filled,
 (payload->>'price')::numeric avg_price,(payload->>'fees')::numeric fees,payload->>'reason' reason,
 payload->>'ref' ref, recorded_at from penny_live.events where kind='order'
 order by payload->>'ref',recorded_at desc;
create view penny_live.daily with(security_invoker=true) as select day,
 round((payload->>'equity')::numeric,2) equity,round((payload->>'cash')::numeric,2) cash,
 round((payload->>'daily_pnl')::numeric,2) daily_pnl,round((payload->>'total_pnl')::numeric,2) total_pnl,
 round((payload->>'realized')::numeric,2) realized,round((payload->>'unrealized')::numeric,2) unrealized,
 round((payload->>'return_pct')::numeric,3) return_pct,round((payload->>'drawdown_pct')::numeric,3) drawdown_pct,
 round((payload->>'max_dd_pct')::numeric,3) max_dd_pct,(payload->>'closed')::int closed,
 round((payload->>'win_pct')::numeric,1) win_pct,payload->'positions' positions,recorded_at
 from penny_live.events where kind='close';
commit;
