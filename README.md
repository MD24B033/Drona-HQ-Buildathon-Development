# Drona HQ — Autonomous SDR

A B2B sales automation platform. You pick the target companies and
describe your ideal customer; a pipeline of agents finds the right
people, scores them, researches them, decides who is worth contacting,
writes the message, and handles the reply.

Built on FastAPI, Next.js, Supabase (Postgres + pgvector) and Gemini.

> **Architecture map** — [`docs/architecture.html`](docs/architecture.html)
> is a standalone page with diagrams of the topology, request lifecycle,
> agent pipeline, retrieval loop and deployment wiring. Open it in a
> browser; it needs no build step.

---

## Contents

- [How it works](#how-it-works)
- [The agent pipeline](#the-agent-pipeline)
- [Tech stack](#tech-stack)
- [Project structure](#project-structure)
- [Database](#database)
- [Local setup](#local-setup)
- [Using it](#using-it)
- [Configuration](#configuration)
- [API reference](#api-reference)
- [Deploying](#deploying)
- [Safety rails](#safety-rails)
- [Known limitations](#known-limitations)
- [Troubleshooting](#troubleshooting)

---

## How it works

A **campaign** is the unit of work. It owns a set of target companies, one
or more **ICPs** (ideal customer profiles), a knowledge base, and a
configuration for each agent. Agents read from the campaign, act on its
prospects, and write their output to dedicated tables so every decision
stays auditable.

### Request flow

Supabase is used by the browser **for authentication only**. Every read
and write goes through the API, which holds the service-role key and
scopes each query to the signed-in profile.

```
Browser ──(Supabase Auth: sign in)──► Supabase
   │
   │  Authorization: Bearer <supabase access token>
   ▼
FastAPI ──(verifies token, resolves profile)──► Supabase (service role)
   │
   └──► Gemini  (agent reasoning + embeddings)
```

**Why the browser does not talk to the database.** Row Level Security is
enabled and the anon key returns zero rows from every table. Rather than
maintain a parallel set of RLS policies that must stay in sync with the
application's own authorization rules, all data access is centralised in
the API, which enforces ownership in one place (`core/auth.py`). The
service-role key never leaves the server.

---

## The agent pipeline

Agents run in dependency order. Each writes to its own table, and every
execution — success or failure, with latency and model — is recorded in
`agent_runs`.

| # | Agent | Reads | Writes |
|---|---|---|---|
| 1 | **Prospect discovery** | `companies`, `icps`, `campaigns` | `prospects` |
| 2 | **ICP fitment** | `prospects`, `icps` | `prospect_icp_matches` |
| 3 | **Research** | qualified matches + knowledge base | `prospect_research` |
| 4 | **Strategy** | research + today's `outreach_events` | `outreach_strategies` |
| 5 | **Personalization** | everything above | `outreach_events` (draft) |
| 6 | **Conversation** | the draft, then the reply | `conversations`, `conversation_messages` |
| 7 | **Follow-up** | the thread | `followup_plans` |

Run them individually, or run several in order via
`POST /agents/pipeline/run`. The orchestrator skips stages with nothing
to do and never lets one prospect's failure stop the rest.

### Retrieval

Stages 3–7 ground themselves in the campaign knowledge base. Documents
are chunked (`rag/chunking.py`), embedded with `gemini-embedding-001`
into `knowledge_chunks` as `vector(768)`, and retrieved through the
`match_knowledge_chunks` Postgres RPC. Retrieval is best-effort: a
campaign with no knowledge base still runs, just with less context.

### Agent configuration

Every campaign gets a row per agent in `campaign_agents`. Each can be
disabled, or given a custom `system_prompt`, without touching code.
`agents/registry.py` resolves the class and its per-campaign config at
call time.

---

## Tech stack

| Layer | Choice |
|---|---|
| Frontend | Next.js 16 (App Router), React 19, TypeScript, Tailwind v4 |
| Backend | FastAPI, Pydantic v2, Python 3.12 |
| Database | Supabase Postgres + pgvector |
| Auth | Supabase Auth (email/password + Google OAuth) |
| LLM | Gemini (`gemini-3.5-flash`), `gemini-embedding-001` |
| Hosting | Vercel (frontend), Railway (backend) |

---

## Project structure

```
.
├── railway.json               Railway build + start config
├── .python-version            Pins Python for the backend build
├── requirements.txt
│
├── app/api/                   FastAPI application (run from here)
│   ├── main.py                App factory, CORS, health
│   ├── schemas.py             Pydantic request bodies
│   ├── core/
│   │   ├── config.py          All env-driven settings
│   │   ├── auth.py            Token verification + ownership checks
│   │   ├── gemini.py          Shared client, JSON parsing, retries
│   │   ├── channels.py        Outbound delivery adapters
│   │   └── runs.py            agent_runs / outreach_events telemetry
│   ├── db/supabase_client.py  Service-role client
│   ├── rag/                   chunking, embeddings, ingest, retrieval
│   ├── routers/               profile, campaigns, companies,
│   │                          knowledge, conversations, agents
│   └── agents/
│       ├── registry.py        Agent lookup + per-campaign config
│       ├── orchestrator.py    Multi-stage pipeline runner
│       ├── prospect_discovery/
│       ├── ICP_fitment/
│       ├── research_agent/
│       ├── strategy/
│       ├── personalization_agent/
│       ├── conversation_agent/
│       └── followup_agent/
│
└── Drona HQ frontend/frontend/   Next.js app (Vercel root directory)
    └── app/
        ├── lib/api.ts            Typed client for every endpoint
        ├── lib/supabase/         Auth client + session helpers
        ├── auth/, onboarding/    Sign in, company setup
        ├── dashboard/            Campaign list, detail, settings, ICPs
        └── components/dashboard/campaign/
                                  One component per campaign tab
```

---

## Database

17 tables. The ones you will touch most:

| Table | Purpose |
|---|---|
| `profiles` | User + their company details, `onboarding_completed` |
| `campaigns` | Objective, geography, personas, limits, agent instructions |
| `icps` | Named profiles with free-form `criteria` jsonb |
| `companies` / `prospects` | The shared pool of orgs and people |
| `campaign_companies` | Which companies a campaign targets |
| `prospect_icp_matches` | Score, confidence, decision, reasoning, evidence |
| `prospect_research` | Summaries, pain points, buying signals, versioned |
| `outreach_strategies` | Per-prospect channel, step, delay, constraints |
| `conversations` / `conversation_messages` | Threads and every message |
| `followup_plans` | Next touch, channel, stop reason |
| `knowledge_documents` / `knowledge_chunks` | RAG source + embeddings |
| `campaign_agents` | Per-campaign enable/disable + prompt overrides |
| `agent_runs` / `outreach_events` | Execution history and activity feed |

### CHECK constraints worth knowing

These are enforced in the database and will reject a write that does not
match. They are **not** obvious from a plain column listing:

| Column | Allowed values |
|---|---|
| `conversations.status` | `active`, `paused`, `escalated`, `closed` |
| `followup_plans.status` | `active`, `paused`, `completed`, `stopped` |
| `conversation_messages.direction` | `inbound`, `outbound` |
| `conversation_messages.sender_type` | `agent`, `prospect`, `human` |
| `prospect_icp_matches.decision` | `qualified`, `disqualified`, `needs_review` |

Finer-grained conversation state (awaiting reply, replied, and so on)
lives in `conversations.next_action`, which is free text.

Composite unique constraints back the upserts on
`prospect_icp_matches (prospect_id, icp_id)`,
`prospect_research`, `outreach_strategies` and `followup_plans`
(`prospect_id, campaign_id`), and `campaign_agents (campaign_id, agent_type)`.

> `campaign_companies` has **no** `created_at` column, despite what some
> schema exports suggest.

---

## Local setup

### Prerequisites

- Python 3.10+ (3.12 recommended — it is what the deployment pins)
- Node.js 20.9+
- A Supabase project with the schema above and the
  `match_knowledge_chunks` RPC
- A Gemini API key

### Backend

```bash
pip install -r requirements.txt
```

Copy `app/api/.env.example` to `app/api/.env` and fill in `SUPABASE_URL`,
`SUPABASE_KEY` (**service role**, not anon) and `GEMINI_API_KEY`.

Imports are relative to `app/api`, so start it from there:

```bash
cd "app/api" && uvicorn main:app --reload --port 8000
```

Interactive API docs: <http://localhost:8000/docs>
Health check: <http://localhost:8000/health>

### Frontend

Copy `.env.example` to `.env.local` inside the frontend directory and
fill in the Supabase URL, the **anon** key, and `NEXT_PUBLIC_API_URL`.

```bash
npm install --prefix "Drona HQ frontend/frontend"
```

```bash
npm run dev --prefix "Drona HQ frontend/frontend"
```

Open <http://localhost:3000>.

---

## Using it

1. **Sign up**, then complete company onboarding. Your company details
   are given to the agents as context.
2. **Create a campaign.** It requires a first ICP — a campaign without
   one cannot run any agent.
3. **Companies tab** — select target companies. Nothing runs until at
   least one is selected. You can add new companies inline.
4. **Knowledge tab** — paste product, pricing and proof-point material.
   Use *Test retrieval* to see exactly what the agents will retrieve for
   a given question. Without this, agents can only use the campaign
   fields and prospect data, and will refuse to answer detailed
   questions rather than invent facts.
5. **Agents tab** — run the pipeline. Select stages; `outreach` is the
   only one that contacts anybody and is off by default.
6. **Prospects tab** — expand any prospect to see its ICP reasoning,
   research, strategy and follow-up plan, and to run a single agent
   against just that person.
7. **Conversations tab** — read threads, and paste a prospect reply to
   let the conversation agent classify it and decide the next step.
8. **Activity tab** — every agent run with latency, model and errors,
   plus the outreach plan, follow-up queue and event feed.

---

## Configuration

### Backend (`app/api/.env`)

| Variable | Default | Purpose |
|---|---|---|
| `SUPABASE_URL` | — | **Required.** Project URL |
| `SUPABASE_KEY` | — | **Required.** Service role key |
| `GEMINI_API_KEY` | — | **Required.** |
| `GEMINI_MODEL` | `gemini-3.5-flash` | Default model for every agent |
| `GEMINI_FALLBACK_MODEL` | `gemini-3.5-flash-lite` | Used when the primary stays saturated |
| `EMBEDDING_MODEL` | `gemini-embedding-001` | Must output 768 dims |
| `<AGENT>_MODEL` | — | Per-agent override, e.g. `RESEARCH_MODEL` |
| `FRONTEND_URL` | `http://localhost:3000,…` | Comma-separated CORS origins |
| `FRONTEND_URL_REGEX` | unset | Origin pattern, for Vercel previews |
| `RAG_TOP_K` | `8` | Chunks retrieved per query |
| `RAG_MIN_SIMILARITY` | `0.35` | Retrieval cutoff |
| `CHUNK_SIZE` / `CHUNK_OVERLAP` | `1200` / `200` | Words per chunk |
| `ICP_FITMENT_CONCURRENCY` | `10` | Parallel Gemini calls |
| `ICP_FITMENT_BATCH_SIZE` | `100` | Prospects saved per batch |
| `ICP_FITMENT_MAX_RETRIES` | `3` | Retries per prospect before giving up |
| `ICP_FITMENT_RETRY_DELAY` | `1` | Base backoff in seconds |
| `DEFAULT_DAILY_TARGET` | `20` | Strategy agent's default target |
| `MAX_DAILY_TARGET` | `50` | Hard ceiling the model cannot exceed |
| `STRATEGY_MIN_MATCH_SCORE` | `70` | Eligibility floor |
| `STRATEGY_MIN_CONFIDENCE` | `50` | Eligibility floor |
| `DISCOVERY_MAX_CANDIDATES` | `20` | Candidates per company |
| `CHANNEL_SIMULATION` | `true` | Record sends without delivering |
| `CHANNEL_<NAME>_ENABLED` | `false` | Enable a real provider adapter |

### Frontend (`.env.local`)

| Variable | Purpose |
|---|---|
| `NEXT_PUBLIC_SUPABASE_URL` | Project URL |
| `NEXT_PUBLIC_SUPABASE_ANON_KEY` | **Anon** key — never the service role key |
| `NEXT_PUBLIC_API_URL` | Backend base URL, no trailing slash |

`NEXT_PUBLIC_*` values are inlined at build time. If `NEXT_PUBLIC_API_URL`
is missing, the production build **fails** with a message naming it,
rather than shipping an app that calls the visitor's own machine.

---

## API reference

All routes except `/` and `/health` require
`Authorization: Bearer <supabase access token>`.

### Profile
```
GET    /profile
PATCH  /profile
```

### Campaigns, ICPs, companies, agents
```
GET    /campaigns
POST   /campaigns                              create with first ICP
GET    /campaigns/{id}                         detail + icps, companies, stats
PATCH  /campaigns/{id}
DELETE /campaigns/{id}

GET    /campaigns/{id}/icps
POST   /campaigns/{id}/icps
GET    /campaigns/{id}/icps/{icp_id}
PATCH  /campaigns/{id}/icps/{icp_id}
DELETE /campaigns/{id}/icps/{icp_id}           refuses to remove the last one

GET    /campaigns/{id}/companies
PUT    /campaigns/{id}/companies               replace the selection

GET    /campaigns/{id}/agents
PATCH  /campaigns/{id}/agents/{agent_type}     enable/disable, custom prompt
```

### Knowledge base
```
GET    /campaigns/{id}/knowledge
POST   /campaigns/{id}/knowledge               saves, chunks and embeds
GET    /campaigns/{id}/knowledge/{doc_id}
PATCH  /campaigns/{id}/knowledge/{doc_id}      re-embeds if content changed
DELETE /campaigns/{id}/knowledge/{doc_id}
POST   /campaigns/{id}/knowledge/{doc_id}/reindex
POST   /campaigns/{id}/knowledge/search        the agents' own vector search
```

### Data
```
GET    /companies            ?search=
POST   /companies
GET    /companies/{id}
GET    /prospects            ?campaign_id=&decision=
GET    /prospects/{id}       ?campaign_id=
GET    /conversations        ?campaign_id=&status=
GET    /conversations/{id}   thread + messages
GET    /events               ?campaign_id=     activity feed
GET    /strategies           ?campaign_id=
GET    /followups            ?campaign_id=
```

### Agents
```
POST   /agents/discovery/run
POST   /agents/icp-fitment/run
GET    /agents/icp-fitment/{icp_id}/results    scores + metrics
POST   /agents/research/run
POST   /agents/strategy/run
POST   /agents/personalization/run             drafts without sending
POST   /agents/conversation/outreach           drafts and sends
POST   /agents/conversation/reply              classifies an inbound reply
POST   /agents/followup/run
POST   /agents/pipeline/run                    several stages, in order
GET    /agents/pipeline/stages
GET    /agents/runs          ?campaign_id=&agent_type=
GET    /agents/runs/{id}
```

Agent failures map to meaningful statuses: `404` unknown ICP or
prospect, `409` agent disabled for this campaign, `429` Gemini quota
exhausted, `503` model temporarily overloaded.

---

## Deploying

Frontend on Vercel, backend on Railway, both from this one repository.

### 1. Push

```bash
git add -A && git commit -m "Deploy setup" && git push
```

### 2. Backend on Railway

1. **New Project → Deploy from GitHub repo**, pick this repo.
2. Leave **Root Directory** empty. `railway.json` handles the rest:
   Nixpacks installs from `requirements.txt`, then starts uvicorn from
   `app/api` bound to `0.0.0.0:$PORT`. `.python-version` pins Python.
3. Add **Variables**: `SUPABASE_URL`, `SUPABASE_KEY` (service role),
   `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_FALLBACK_MODEL`,
   `CHANNEL_SIMULATION=true`, and `FRONTEND_URL` (filled in at step 4).
4. **Settings → Networking → Generate Domain**, then confirm
   `https://<your-api>/health` returns
   `{"status":"healthy","database":"connected"}`.

### 3. Frontend on Vercel

1. **Add New → Project**, import the same repo.
2. Set **Root Directory** to `Drona HQ frontend/frontend`. This is the
   setting that matters — Vercel autodetects Next.js from there.
3. Add `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY` and
   `NEXT_PUBLIC_API_URL` (the Railway URL) for every environment.
4. Deploy and copy the production URL.

### 4. Connect the two

1. In Railway, set `FRONTEND_URL` to the Vercel production URL and
   redeploy.
2. For preview deployments, set `FRONTEND_URL_REGEX` to a pattern such
   as `https://your-app-.*\.vercel\.app`. Keep it specific — credentials
   are allowed on these requests, so a bare `.*` would open the API to
   any origin.
3. In **Supabase → Authentication → URL Configuration**:
   - **Site URL** → the Vercel production URL (used by confirmation
     emails)
   - **Redirect URLs** → add `https://<your-app>.vercel.app/auth/callback`
     and `http://localhost:3000/auth/callback`

---

## Safety rails

- **Limits are enforced in code, not by the model.** The strategy agent
  is handed its remaining daily capacity, and its output is clamped to
  it regardless of what it returns.
- **Escalation over invention.** The conversation agent hands off to a
  human when a reply needs information it does not have — pricing,
  contracts, legal or security terms — and when a prospect asks to be
  removed it stops the sequence and closes the thread.
- **No fabrication.** Every agent is instructed that missing information
  lowers confidence rather than becoming a claim, and evidence must come
  from supplied data.
- **Outreach is opt-in.** It is the only pipeline stage that contacts
  anyone, is excluded from the default selection, and is flagged in the
  UI before you run it.
- **Kill switch.** Any agent can be disabled per campaign; the pipeline
  then returns `409` for it rather than running it.

---

## Going live

Every channel stays **simulated** until you give it credentials and set
its `CHANNEL_<NAME>_ENABLED=true`. `GET /integrations` (and
**Dashboard → Integrations** in the app) shows what is connected, what
is missing and the webhook URLs to register. All variables are listed in
`app/api/.env.example`.

### 0. Run the migration (once)

Open Supabase → SQL Editor and run
[`supabase/migrations/20261130000000_marketing_automation.sql`](supabase/migrations/20261130000000_marketing_automation.sql).
It is idempotent. It adds contact columns to `prospects`,
`campaigns.send_settings`, delivery state on messages, and the
`suppression_list`, `message_events` and `jobs` tables plus the
`claim_next_job()` function the worker uses.

Then set `PUBLIC_API_URL` (your Railway URL) and a long random
`APP_SECRET` on the backend.

### 1. Email — Resend

1. Verify a sending domain in Resend (use a subdomain such as
   `mail.yourco.com` so cold email cannot hurt your main domain), and
   warm it up: start at 20–30/day and raise caps over weeks.
2. Set `RESEND_API_KEY`, `EMAIL_FROM`, `COMPANY_POSTAL_ADDRESS`,
   `CHANNEL_EMAIL_ENABLED=true`.
3. **Replies:** enable inbound on a domain, set `EMAIL_REPLY_DOMAIN`.
   Outgoing mail uses `reply+<conversation_id>@` so replies thread exactly.
4. **Webhooks:** add `https://<api>/webhooks/resend` for `email.*`
   events (sent, delivered, opened, clicked, bounced, complained,
   received) and set `RESEND_WEBHOOK_SECRET` to its signing secret.

Every email gets a signed unsubscribe link and RFC 8058 one-click
`List-Unsubscribe` headers. Hard bounces and complaints are suppressed
automatically.

### 2. SMS + voice — Twilio

Set `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER` (or
`TWILIO_MESSAGING_SERVICE_SID`), then `CHANNEL_SMS_ENABLED=true` /
`CHANNEL_VOICE_ENABLED=true`. On the number, set **A message comes in**
to `https://<api>/webhooks/twilio/sms`. Status callbacks are set per
message automatically. US numbers need A2P 10DLC registration before
carriers will deliver. First SMS touches append "Reply STOP to opt out";
STOP replies are suppressed. Voice reads the drafted script as a
voicemail-style call.

### 3. LinkedIn — Unipile

Connect your LinkedIn account in Unipile, then set `UNIPILE_DSN`,
`UNIPILE_API_KEY`, `UNIPILE_ACCOUNT_ID`, `CHANNEL_LINKEDIN_ENABLED=true`.
First-degree connections get a DM; everyone else gets an invitation with
the first 300 characters as the note. Register a webhook to
`https://<api>/webhooks/unipile` for `message_received` and
`new_relation`, with a custom header `X-Webhook-Secret` equal to
`UNIPILE_WEBHOOK_SECRET`. **LinkedIn restricts automated accounts — keep
the daily cap at 20 or lower.**

### 4. Enrichment — Apollo

Set `APOLLO_API_KEY`. Discovery then merges Apollo's people database
with Gemini's web search, and a new **enrichment** pipeline stage (after
ICP fitment) looks up verified emails for qualified prospects only, so
credits are not spent on people you would never contact. Each lookup
spends Apollo credits; prospects Apollo could not match are not retried.

### Sending rules (per campaign → Delivery tab)

Enforced in code for every live send, including automatic follow-ups:
timezone-aware send window and days, daily caps per channel, sender
identity, and whether due follow-ups send automatically. The suppression
list is checked on every send, live or simulated.

### Background worker

Pipelines, enrichment, webhook replies and follow-ups run as rows in
`jobs`, executed by a worker inside the API process
(`WORKER_ENABLED=true`). Failed jobs retry with backoff. A scheduler
turns due `followup_plans` into sends every minute, so sequences
continue on their own. The UI's **Run pipeline** now enqueues a job and
polls it, so long runs no longer hit request timeouts.

New endpoints: `POST /jobs/pipeline`, `GET /jobs`, `GET /jobs/{id}`,
`GET /integrations`, `GET|POST|DELETE /suppression`,
`POST /prospects/{id}/enrich`, `POST /campaigns/{id}/enrich`,
`GET|PUT /campaigns/{id}/send-settings`,
`GET /analytics/campaigns/{id}`, `GET /analytics/overview`, plus the
`/webhooks/*` and `/unsubscribe/{token}` routes.

---

## Known limitations

- **Free-tier Gemini quota** is per day per model and is the first wall
  you will hit — a full pipeline run needs far more than it allows.
- **Discovery without Apollo** depends on Google Search grounding and
  returns nothing for companies with little public presence.
- **No calendar booking yet.** A `meeting_request` reply is classified
  and escalated to you; it does not book a slot automatically.
- **Voice is one-way.** Calls read a script; there is no live AI voice
  conversation.
- **Analytics are computed per request** — fine to tens of thousands of
  messages per campaign; move to a SQL view beyond that.
- **The root page (`/`) and `/helix` show the Helix design prototype
  with static demo data.** The working app is `/dashboard`.

---

## Troubleshooting

**`429` with a quota message.** The Gemini key is out of daily quota for
that model. Enable billing, or point `GEMINI_MODEL` at a model that
still has quota.

**`503` from an agent.** The model is momentarily saturated. Calls
already retry with backoff and fall back to `GEMINI_FALLBACK_MODEL`;
retry in a minute.

**CORS errors in the browser.** `FRONTEND_URL` on the backend must match
the frontend's origin exactly — scheme included, no trailing slash. For
Vercel previews use `FRONTEND_URL_REGEX`.

**Build fails with `NEXT_PUBLIC_API_URL is not set`.** Intentional — add
the variable in Vercel and redeploy. It is inlined at build time, so
setting it afterwards requires a rebuild.

**Strategy reports "no eligible prospects".** Prospects must be
`qualified` with `match_score ≥ 70` and `confidence ≥ 50`. A vague ICP
will disqualify everyone — check the reasoning on the Prospects tab and
tighten the ICP criteria.

**Knowledge document shows "not searchable".** Embedding failed during
ingestion. Use **Reindex** on that document.

**`ModuleNotFoundError` starting the backend.** Imports are relative to
`app/api`; start uvicorn from that directory.
