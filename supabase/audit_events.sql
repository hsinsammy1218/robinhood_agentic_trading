-- Audit trail for robinhood-agentic (run with RLS enabled).
-- Service-role inserts from Render bypass RLS; anon/authenticated have no policies.

create table if not exists public.audit_events (
  id                bigserial primary key,
  created_at        timestamptz not null default now(),
  timestamp_utc     timestamptz not null,
  run_id            text not null,
  environment       text not null,
  source            text not null,
  event_type        text not null,
  category          text not null,
  signal_id         text,
  ticker            text,
  action            text,
  order_id          text,
  rejection_reason  text,
  approval_status   text,
  envelope          jsonb not null
);

alter table public.audit_events enable row level security;

create index if not exists audit_events_signal_id_idx
  on public.audit_events (signal_id);

create index if not exists audit_events_event_type_idx
  on public.audit_events (event_type, timestamp_utc desc);

create index if not exists audit_events_run_id_idx
  on public.audit_events (run_id);

create index if not exists audit_events_category_idx
  on public.audit_events (category, timestamp_utc desc);
