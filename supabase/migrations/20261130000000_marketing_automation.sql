-- ============================================================
-- Drona HQ: live channels, compliance, background jobs, analytics
--
-- Run once in Supabase -> SQL Editor (or `supabase db push`).
-- Every statement is idempotent, so re-running it is safe.
-- ============================================================


-- ------------------------------------------------------------
-- 1. Contact data on prospects (filled by Apollo enrichment)
-- ------------------------------------------------------------

alter table public.prospects add column if not exists email text;
alter table public.prospects add column if not exists email_status text;      -- verified | guessed | unavailable | ...
alter table public.prospects add column if not exists phone text;             -- E.164
alter table public.prospects add column if not exists linkedin_provider_id text; -- Unipile member id, cached
alter table public.prospects add column if not exists enrichment jsonb not null default '{}'::jsonb;
alter table public.prospects add column if not exists enriched_at timestamptz;

create index if not exists prospects_email_idx on public.prospects (lower(email));
create index if not exists prospects_phone_idx on public.prospects (phone);


-- ------------------------------------------------------------
-- 2. Per-campaign sending rules
--    {
--      "timezone": "America/New_York",
--      "window_start_hour": 9, "window_end_hour": 17,
--      "send_days": [1,2,3,4,5],          -- ISO weekday, Mon=1
--      "daily_caps": {"email": 50, "sms": 20, "linkedin": 20, "voice": 10},
--      "from_name": "Asha from Acme", "from_email": "asha@mail.acme.com",
--      "auto_send_followups": true
--    }
-- ------------------------------------------------------------

alter table public.campaigns add column if not exists send_settings jsonb not null default '{}'::jsonb;


-- ------------------------------------------------------------
-- 3. Delivery state on messages
-- ------------------------------------------------------------

alter table public.conversation_messages add column if not exists delivery_status text;  -- queued | sent | delivered | opened | clicked | bounced | complained | failed | simulated
alter table public.conversation_messages add column if not exists provider text;

create index if not exists conversation_messages_channel_message_id_idx
    on public.conversation_messages (channel_message_id);


-- ------------------------------------------------------------
-- 4. Suppression list (unsubscribes, bounces, complaints, manual)
-- ------------------------------------------------------------

create table if not exists public.suppression_list (
    id          uuid primary key default gen_random_uuid(),
    profile_id  uuid not null references public.profiles(id) on delete cascade,
    channel     text not null check (channel in ('email', 'sms', 'voice', 'linkedin', 'all')),
    value       text not null,             -- lower-cased email, E.164 phone, or LinkedIn URL
    reason      text not null default 'manual', -- unsubscribe | bounce | complaint | stop_keyword | manual
    source      text,
    created_at  timestamptz not null default now(),
    unique (profile_id, channel, value)
);

create index if not exists suppression_list_value_idx on public.suppression_list (value);
alter table public.suppression_list enable row level security;


-- ------------------------------------------------------------
-- 5. Provider delivery events (webhooks from Resend / Twilio / Unipile)
-- ------------------------------------------------------------

create table if not exists public.message_events (
    id                 uuid primary key default gen_random_uuid(),
    campaign_id        uuid references public.campaigns(id) on delete cascade,
    prospect_id        uuid references public.prospects(id) on delete set null,
    conversation_id    uuid references public.conversations(id) on delete set null,
    message_id         uuid references public.conversation_messages(id) on delete set null,
    channel            text,
    provider           text not null,
    provider_event_id  text,
    channel_message_id text,
    event_type         text not null,  -- sent | delivered | opened | clicked | bounced | complained | failed | replied | unsubscribed
    payload            jsonb not null default '{}'::jsonb,
    occurred_at        timestamptz not null default now(),
    created_at         timestamptz not null default now()
);

create unique index if not exists message_events_provider_event_uidx
    on public.message_events (provider, provider_event_id)
    where provider_event_id is not null;
create index if not exists message_events_campaign_idx on public.message_events (campaign_id, event_type, occurred_at);
alter table public.message_events enable row level security;


-- ------------------------------------------------------------
-- 6. Background job queue
-- ------------------------------------------------------------

create table if not exists public.jobs (
    id           uuid primary key default gen_random_uuid(),
    profile_id   uuid references public.profiles(id) on delete cascade,
    campaign_id  uuid references public.campaigns(id) on delete cascade,
    kind         text not null,        -- pipeline | agent | inbound_reply | followup_send | enrichment
    payload      jsonb not null default '{}'::jsonb,
    status       text not null default 'queued'
                 check (status in ('queued', 'running', 'completed', 'failed', 'cancelled')),
    result       jsonb,
    error        text,
    attempts     int not null default 0,
    max_attempts int not null default 3,
    run_after    timestamptz not null default now(),
    locked_at    timestamptz,
    started_at   timestamptz,
    finished_at  timestamptz,
    created_at   timestamptz not null default now()
);

create index if not exists jobs_queue_idx on public.jobs (status, run_after);
create index if not exists jobs_campaign_idx on public.jobs (campaign_id, created_at desc);
alter table public.jobs enable row level security;

-- Atomically claim the next runnable job. FOR UPDATE SKIP LOCKED makes it
-- safe to run several API replicas against the same queue.
create or replace function public.claim_next_job(stale_after_seconds int default 900)
returns setof public.jobs
language plpgsql
as $$
declare
    claimed public.jobs;
begin
    select * into claimed
    from public.jobs
    where (status = 'queued' and run_after <= now())
       or (status = 'running' and locked_at < now() - make_interval(secs => stale_after_seconds))
    order by run_after
    limit 1
    for update skip locked;

    if not found then
        return;
    end if;

    update public.jobs
       set status = 'running',
           locked_at = now(),
           started_at = coalesce(started_at, now()),
           attempts = attempts + 1
     where id = claimed.id
    returning * into claimed;

    return next claimed;
end;
$$;


-- ------------------------------------------------------------
-- 7. Follow-up scheduling lock (prevents double sends)
-- ------------------------------------------------------------

alter table public.followup_plans add column if not exists last_sent_at timestamptz;
alter table public.followup_plans add column if not exists locked_until timestamptz;

create index if not exists followup_plans_due_idx
    on public.followup_plans (status, next_action_at);
