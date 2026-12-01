# Wholesale AI Partners — Python version (v2.8.0, Phase 8, 2026-12-01)

A working Python + FastAPI build of Wholesale AI Partners, from the master
prompt at `~/workspace/client-acquisition/wholesale-ai-partners-master-prompt.md`
(also in the GitHub repo `isaiahadebayo53-rgb/wholesale-ai-partners`).

Public name: **Wholesale AI Partners** — AI agent for US real estate wholesalers.
Tagline: "Your AI agent qualifies seller leads, follows up, and books
appointments, so no lead is lost."

## Audit (v2, 2026-11-30)

Inspected before changing anything. Source of truth is this Python version:
it is the only runnable backend. The static artifact `wholesale-ai-partners`
is the UI source of truth for the six named sample leads; the GitHub repo
is not checked out locally here, so HEAD `b3f3e600` was not assumed latest.

What worked in v1: chat-first UI, deterministic BANT scoring, Day 3/7/14
follow-up drafts, appointment overlap check, pipeline, keyword KB with
citations, connector store, server-side usage counters, API keys (hashed).

What was demo only in v1: single user with no login (anyone could read
anyone's data), no migrations, free limits were 3 replies/day (the master
prompt says 5), seed leads were not the six named leads from the prompt,
connector "connect" was simulated (it claimed connected with no OAuth),
Upgrade activated Pro with no payment, follow-ups never became due/overdue
on their own, no background scheduler, no per-user data separation.

What was replaced in v2: auth + per-user isolation, migrations (v1 -> v2,
old data preserved under a non-login legacy user), sample leads, free
limits, connector connect (now honest 501 with exact setup needed),
upgrade (now demo-only, plan unchanged), follow-up lifecycle, scheduler.

What was preserved: all v1 endpoints that still make sense (same paths,
plus `/api/integrations` aliasing `/api/connectors`), the chat-first UI
and dark-purple brand, the rule-based agent, the 10 starter KB files,
the API-key system (hashed, show-once, revoke).

Appropriate backend architecture: FastAPI + SQLite for a single server
(now), with the schema already shaped for Postgres (`user_id` on every
row, migrations, no cross-user queries). Move to Postgres + a real
scheduler (APScheduler/Celery) and object storage when there are many
users or a second server.

## What v2 does

- **Accounts.** Register / log in with email + password (PBKDF2-HMAC-SHA256,
  200k rounds). Bearer sessions, 30 days. Every lead, conversation,
  follow-up, appointment, KB source, key and usage row belongs to a user.
  A user cannot read another user's lead (404). Registering copies the
  six SAMPLE leads into your account, marked SAMPLE.

## What v2.1 fixed (Phase 1 bug fixes, 2026-11-30)

All five known defects from the feature inventory, tested in `test_api.py`
(167 checks, all passing):

1. **Manual scores can no longer be silently overwritten.** A manual score
   lives in `manual_score` / `manual_score_reason`, separate from the
   automatic BANT score. Qualifying, editing lead fields, or chatting
   preserves it. `score_source` ("manual" / "automatic") is shown on every
   lead, in chat, Leads, Pipeline and the lead detail view. Explicit
   recalculation only: `POST /api/leads/{id}/score/recalculate`
   `{"confirm": true}` or `DELETE /api/leads/{id}/score`; both record the
   change in lead history with a reason.
2. **Appointments respect the user's time zone and history.**
   Past bookings and past reschedules are rejected (400) against the
   current time in the user's configured time zone. 10:15 blocks 10:15,
   allows 10:30 only when the 30-minute duration permits it (10:45 is
   adjacent and allowed); rescheduling excludes the appointment itself
   from the overlap check, including rescheduling to the same time.
   Cancelling records a reason and `cancelled_at`, keeps the appointment
   visible, and moves the lead back to "Follow-up required" only if its
   stage is still "Appointment scheduled" — if the lead has since moved
   on (e.g. to Under contract), its stage is left alone.
3. **Knowledge-base retrieval is now TF-IDF, not keyword matching**
   (`app/retrieval.py`): stemming, a synonym map (buy/purchase,
   price/cost, house/home, city/area, etc.), TF-IDF cosine ranking over
   starter guides plus the user's own sources. Chat always searches the
   KB for questions that match no command — the old trigger-word list is
   gone. Only sources with status `indexed` are cited; a question with
   no match gets an honest "I do not have that" and no citation.
   Semantic (embedding) search is not available in this environment —
   no embedding service is configured — so TF-IDF is the best retrieval
   the architecture permits.
4. **Follow-up cycles are explicit and predictable.** Lifecycle:
   draft → approved / scheduled → due → overdue → sent / failed /
   cancelled. Approving sets the status (it never claims a send). A new
   cycle starts only via `POST /api/followups/{lead_id}/next-cycle`,
   which requires the previous cycle to be finished (all sent, failed
   or cancelled); the scheduler never creates a cycle. Duplicate
   prevention (unique lead+day+cycle) and opt-out protection unchanged.
5. **Pipeline consistency.** All 11 stages are validated on every stage
   change (unknown stage → 400); stage changes are recorded in lead
   history and reflected in lead detail, chat, pipeline, follow-ups and
   appointments from the single lead record — no duplicate records.

Schema v3 migrates a v2 database in place (adds `cancel_reason` /
`cancelled_at` to appointments, keeps all rows). Verified on a genuine
v2 database.
## What v2.8.0 fixed (2026-12-01, Phase 8 UI / pricing / empty-state corrections)

Mobile screenshots showed "Upgrade, $29/mo" and suggested prompts
"Qualify Marcus Bennett" / "Explain why Denise Carter is warm".
Verified against the actual code: neither string exists in this
codebase. Both come from the superseded static artifact
(`ts-spaces/wholesale-ai-partners`), which hardcodes them and still
shows the old $29 price. This codebase has always charged $27. The
Phase 8 changes make the production app prove that, and fix the real
gaps the screenshots exposed:

- **User-specific suggestions.** New `GET /api/chat/suggestions`
  builds prompts from the authenticated user's own leads only. An
  empty account gets generic suggestions ("Add your first lead",
  "How does lead qualification work?") and never a seeded lead name.
  Lead suggestions name the user's hottest real lead and warmest real
  lead; a SAMPLE lead is suggested only when sample data is explicitly
  enabled, is labelled "(SAMPLE)", and tapping it makes the chat
  answer that it is a demo lead, never qualify or price it as real.
  The chat engine is now name-aware: "Qualify <name>" qualifies that
  lead, and "Explain why <name> is warm" explains that lead's real
  BANT score.
- **One price source of truth.** New public `GET /api/pricing`
  returns price 27, amount_minor 2700, currency USD, from the same
  constants Paystack verifies against. The frontend reads it once and
  every price display (sidebar, header pill, sign-in page, Settings,
  Upgrade page) is built from it; no component hardcodes its own
  price string.
- **Accurate trial display.** The header plan pill now shows the real
  remaining trial time ("Trial · 2 days left") from the
  server-verified trial dates; Settings shows start date, expiry date,
  and hours left; an expired trial shows the real past expiry date;
  a paid Pro subscriber sees no trial countdown or trial restrictions.
- **Mobile chat layout.** The viewport uses dynamic height (`100dvh`)
  with `interactive-widget=resizes-content`, so the Android keyboard
  no longer hides the composer; long suggestion lists collapse behind
  a "Show more suggestions" toggle; tables scroll horizontally
  instead of overflowing; the sidebar overlay closes when a
  destination is picked. There is no fixed bottom navigation bar in
  this app (the one in the screenshots belongs to the old static
  artifact); the composer stays in normal flow above the footer.

Schema unchanged (10). Price unchanged: $27/month.
## What v2.7.0 fixed (2026-12-01, audit repair, no live services added)

The user asked why Marcus Bennett kept showing up when typing fast, and
for a full audit. The causes were in the code, not only the frontend:

- **Sample leads are opt-in only.** Registration no longer seeds the six
  SAMPLE leads. A new account starts empty. Samples appear only when the
  user enables sample data in Settings (`POST /api/settings/sample-data`),
  and turning it off deletes them. Every chat answer, dashboard count,
  report, and deal price uses real leads only (`sample=0`); a sample lead
  can never be sent a follow-up, messaged, or booked an appointment for
  (409). Sample follow-ups and appointments never reach Today.
- **Chat is idempotent.** Every send carries a client `request_id`
  (stored in the new `chat_requests` table). A retry or double-click
  returns the stored reply without a second user message or a second
  usage bump. The frontend disables Send while a request is in flight,
  uses an AbortController with a 60-second timeout, renders replies with
  DOM nodes (no `innerHTML +=` re-parse), and only renders a reply while
  it is still the latest request for the conversation on screen, so a
  delayed reply never overwrites a newer one or leaks into another chat.
  Conversations open by id, not by title string.
- **Leads are scored at creation.** A new lead gets its deterministic
  BANT score and tier at insert, so "Show my hot leads" finds it at once
  instead of waiting for an explicit Qualify.
- **Data questions use the rule engine; live AI gets real data.** Chat
  routes questions about the user's own records (hot leads, today,
  deals, weekly report, buyers, qualify, appointments) to the
  deterministic rule engine. A live provider only answers open questions,
  and only with the user's real data (real leads, today's appointments,
  overdue follow-ups) in its system prompt, with an explicit instruction
  to use only those facts.
- **Trial truth.** `plan_state` no longer resurrects a cancelled or
  expired plan into a trial inside the 3-day window. `/api/plan` returns
  the genuine trial start/expiry dates, days and hours left, billing
  period, and remaining free usage. Pro never expires after 3 days.
- **Paystack hardening.** The `subscription.create` webhook now verifies
  the fetched subscription's customer email matches the account, and
  `_activate_pro` never moves a subscription code onto another user's
  account. Test transport has a `-wrongcustomer` marker for this.
- **Ownership on every query.** Lead history, follow-up and appointment
  lead lookups, dedupe checks, Gmail send, calendar sync, and opt-out
  are all scoped by the authenticated user's id. History by conversation
  id returns 404 for another user's conversation.

Schema v10 migrates a v9 database in place (adds
`users.sample_data_enabled` and the `chat_requests` table, keeps all
rows). Verified on a simulated v9 database.

## What v2.6 added (2026-12-01, live providers implemented in code, no live keys set)

The user asked to "implement it all now". Everything that can be done
in code, without a live key, without paying, and without signing in,
is now in code. Nothing here sends a real message, makes a real call,
creates a real calendar event, or signs a real document until live
credentials are set as server environment variables by the owner.

- **Live AI (app/ai.py).** Provider-agnostic client for OpenAI,
  Anthropic / Claude, Gemini, and any OpenAI-compatible endpoint
  (WAP_AI_PROVIDER, WAP_AI_API_KEY, WAP_AI_MODEL, WAP_AI_BASE_URL,
  server env only). Chat tries the live provider first and always
  falls back to the built-in rule-based agent on error, reporting
  `live_ai_error`. A clearly labelled test transport
  (WAP_AI_TEST_TRANSPORT=1) returns a canned test reply with no
  network call. The key is never logged, returned, or stored.
- **Twilio SMS (app/live.py).** `POST /api/messaging/sms` and
  `POST /api/messaging/missed-call` (the 3 v2.5.0 templates),
  draft-first (approve=true required), opt-out checked, delivery
  recorded from Twilio's response in the new `outbound_messages`
  table. Env: TWILIO_SID / TWILIO_TOKEN / TWILIO_NUMBER. US SMS
  needs 10DLC registration; STOP must mark the lead opt_out.
- **WhatsApp Cloud API (app/live.py).** `POST /api/messaging/whatsapp`,
  same draft-first / opt-out / recorded-delivery contract.
  Env: WHATSAPP_TOKEN / WHATSAPP_PHONE_NUMBER_ID. Plain text works
  inside the 24-hour window; outside it an approved Meta template
  is required.
- **Follow-up send by channel.** `POST /api/followups/send` now
  accepts `channel: sms | whatsapp` (default gmail). Approved,
  opt-out-checked, delivery recorded from the provider.
- **Google Calendar sync (app/gmail.py).** Appointments now attempt
  a Calendar sync on booking (best effort, a sync failure never
  fails the booking) and `POST /api/appointments/{id}/sync-calendar`
  retries it. The OAuth consent now requests `calendar.events` as
  well as `calendar.readonly`, so a Gmail connection made before
  v2.6.0 must reconnect to grant it. Status:
  `GET /api/integrations/calendar/status`.
- **Property data / comps (app/live.py).** Provider interface
  (WAP_PROPERTY_PROVIDER / WAP_PROPERTY_API_KEY /
  WAP_PROPERTY_BASE_URL). `GET /api/leads/{id}/property-estimate`
  returns ARV + comps + deal maths. Without a provider, comps=[]
  and the ARV is the lead's own figure, with a clear note. No comps
  are ever invented.
- **E-signature (app/live.py).** Provider interface
  (WAP_ESIGN_PROVIDER / WAP_ESIGN_API_KEY / WAP_ESIGN_BASE_URL).
  `POST /api/leads/{id}/esign` (approve=true required) creates an
  envelope and records it in `esign_envelopes`; without a provider
  it returns 501, draft only.
- **Cost per contract (weekly report).** `POST /api/reports/spend`
  records marketing spend per source in USD cents (the only spend
  the report ever uses). `GET /api/reports/weekly` now reports
  contracts (Closed leads), total spend, cost per contract overall
  and per source. With no spend recorded, cost per contract is
  null, never invented.
- **Live status.** `GET /api/live/status` reports every provider's
  configured / test-mode state with setup steps, and never returns
  a secret. Schema v9 migrates a v8 database in place (verified on
  a simulated v8 database: rows preserved, new tables created).
- Tests: 384 passed, 0 failed (was 330). New checks cover all of
  the above with the test transports only; no real message, call,
  event, or envelope was sent.

Still NOT live (owner action needed, see the report): a live AI
key, Twilio account + 10DLC, WhatsApp Business app + token,
Google Cloud OAuth client + reconnect for the calendar scope, a
property-data provider account, an e-sign provider account, and
the Render deploy (blocked on Google sign-in verification).

## What v2.4 added (2026-12-01, competitor research + UI redesign)

Research in `COMPETITOR-RESEARCH-2026-12-01.md` (public web search and public YouTube videos only, signed out, no sign-in). Competitors compared: REsimpli, REI Reply, FreedomSoft, Apex Vivus, Follow Up Boss, Structurely / 21X, Hey Rafi, rkindl, AttendTo, AnroAgents, plus the wholesale guides from VeloTouch, Layer3Labs and Ascendix. Prices are as those pages reported them on 28-30 Nov 2026, and are labelled as such in the research file, not as live quotes.

Implemented, all backend, all tested (290 passed, 0 failed):
- Speed-to-lead: a Day 0 instant-response draft is created the moment a lead is added, due now, draft only, cycle 0 so it never blocks the Day 3/7/14 cycle.
- 90-day nurture: opt-in Day 21/30/60/90 drafts, cycle 9, duplicate-proof, opt-out blocked.
- Deal maths: MAO = ARV x 0.70 - repair estimate, offer range 95% of MAO to MAO, verdicts, estimate only, no comps invented. New lead fields: source, ARV, repair estimate (schema v7, migrated in place from v4).
- Today dashboard: GET /api/dashboard/today, hot leads, overdue/due follow-ups, appointments in the next 24 hours with 24h/1h reminders, stale leads (9 days or more), next actions in priority order, sample leads counted separately, never in the call list.
- Pre-call / handoff brief: GET /api/leads/{id}/brief, POST /api/leads/{id}/handoff (records the handoff in lead history, stage unchanged).
- Chat: "What should I do today?" answers from the dashboard; "deal / MAO / offer" prices the hottest lead.
- UI redesign (app/static/index.html): clean ChatGPT-like chat-first layout, dark purple brand, slim sidebar, Today first, a real Add a lead form with source / asking price / ARV / repairs, real Search chats (conversation list), Settings that shows the real account, plan and usage instead of demo values, no fake Attach / Voice buttons, no misleading Share button, SAMPLE badges on every sample lead. Fixed a JavaScript syntax error in the old Appointments view (a `${...}` interpolation inside a single-quoted string) that made the old page script fail to parse; the new file passes `node --check`.

Not implemented, and why: real SMS / voice / missed-call text-back (needs Twilio / WhatsApp Business, live credentials, TCPA / 10DLC compliance, not safe to fake), live AI replies (needs a live provider key, owner approval), property data / comps / skip tracing (paid data providers, no account), e-signatures and contracts, cash-buyer marketplace, mobile app. See the research file for the full list.

## What v2.2 added (Phase 3: Gmail first, 2026-11-30)

Gmail is the first real integration, end to end, for the designated
account **isaiahadebayo53@gmail.com** (user instruction; the Gmail connector's only account is the same address). No other account is used,
and the callback rejects a consent given with a different Google account.

- **Real OAuth 2.0** (`app/gmail.py`, Google's official endpoints only:
  `accounts.google.com/o/oauth2/v2/auth`,
  `oauth2.googleapis.com/token`, `oauth2.googleapis.com/revoke`,
  `gmail.googleapis.com/gmail/v1`). Scopes:
  `gmail.readonly`, `gmail.send`, `calendar.readonly` (calendar scope is
  consented now so the Google Calendar phase reuses it; it is not used yet).
- **Client credentials from server env only**: `WAP_GOOGLE_CLIENT_ID` /
  `WAP_GOOGLE_CLIENT_SECRET`, optional `WAP_GOOGLE_REDIRECT_URI`
  (default `http://127.0.0.1:8000/api/integrations/gmail/callback`).
  Never in frontend code, never in localStorage, never in chat. If they
  are not set, Gmail honestly reports `not_configured` and connect /
  authorize return 501 with the exact Cloud Console setup steps.
- **How Adebayo connects it (one-click consent, no code in chat):**
  1. In Google Cloud Console, create a project, enable the Gmail API and
     the Google Calendar API. 2. APIs & Services > Credentials > Create
     Credentials > OAuth client ID > Web application; add the redirect URI
     above. 3. Set the client ID and secret as server env vars and restart
     the server. 4. In the app, Connect Accounts > Gmail > Connect, sign
     in with isaiahadebayo53@gmail.com in the browser tab that opens.
     If Google shows an unverified-app warning, add the account as a test
     user in the OAuth consent screen. No Google Cloud client ID/secret
     was asked for or given in chat.
- **Tokens stored server-side only**, encrypted (HMAC-SHA256 keystream +
  integrity tag, stdlib only, `app/gmail.py`) in
  `integrations.credential_ref`. Key: `WAP_TOKEN_SECRET` if set, otherwise
  a 0600 key file `app/.token_key` generated once. The API never returns a
  token or the encrypted blob; `GET /api/integrations` returns status /
  account / last_sync / last_error only. Disconnect revokes the refresh
  token at Google, then deletes the stored blob.
- **Inbox read**: `GET /api/integrations/gmail/messages` (read-only,
  updates last_sync / last_error). **Send**: `POST
  /api/integrations/gmail/send` and approved follow-ups: only when Gmail
  is connected, only to a lead with an email, only after approval, never
  to an opted-out lead, never a duplicate (already-sent follow-up is 409).
  Delivery is recorded from Google's response (`gmail_sent:<id>` on
  success, `gmail_failed:<error>` on failure, status `failed`, no outreach
  limit consumed on failure). When Gmail is not connected, follow-up send
  keeps its honest `demo_not_delivered` record and claims nothing real.
- **Endpoints**: `GET /api/integrations/gmail/status`,
  `GET /api/integrations/gmail/authorize`,
  `GET /api/integrations/gmail/callback` (state-tied, no Bearer token),
  `GET /api/integrations/gmail/messages`,
  `POST /api/integrations/gmail/send`,
  `POST /api/integrations/gmail/refresh`,
  `POST /api/integrations/gmail/disconnect`. The Connect Accounts page
  opens the Google authorize URL in a new tab and has a "Check inbox"
  button when Gmail is connected.
- **Tested**: `python3 test_api.py` now **207 passed, 0 failed**
  (167 before + 40 Gmail checks, including unit checks for the authorize
  URL, token encrypt/decrypt roundtrip and RFC822 encoding). A v3
  database was migrated to schema 4 in place (oauth_states table added,
  old lead preserved). Live smoke test on port 8005: health returns
  version 2.2.0, schema 4.
- **Not yet verified live**: no real Google consent has happened yet, so
  no real Gmail send has been confirmed. The connected paths were
  exercised with a clearly labelled test transport
  (`WAP_GMAIL_TEST_TRANSPORT=1` + test-only `test-connect`, gated on
  `WAP_ALLOW_TEST_ACTIVATE=1`). Do not claim live Gmail sending works
  until Adebayo does the one-click consent above and a test send he
  approves (exact recipient / subject / body) returns a real Google
  message id.

- **Chat first, like ChatGPT.** Dark narrow sidebar, centre chat,
  4 chips (Qualify a seller, Draft a follow-up, Book an appointment,
  Show my hot leads), rounded "Ask anything" composer. Conversations
  persist across restarts (new: conversation list, per-conversation
  history in the database).
- **Qualification, BANT, scored in backend code.** Fixed fields, plus
  asking price and estimated value. Budget 25 / Authority 25 / Need 25 /
  Timeline 25, documented in `score_lead()`. Hot 80–100, Warm 50–79,
  Cold under 50, with a breakdown and a missing-information list.
  The six SAMPLE leads score exactly 92 / 86 / 74 / 68 / 47 / 32.
  Manual score changes are recorded in lead history with a reason and
  are never silently overwritten by automatic scoring.
- **Follow-up Day 3 / 7 / 14 + nurture.** Draft-first, approve before
  sending, duplicate prevention (unique lead+day+cycle), opt-out stops
  all future follow-ups, outreach history. A background scheduler thread
  marks follow-ups due/overdue from real timestamps (and
  `POST /api/followups/run-scheduler` runs it on demand). Sending is
  recorded honestly as `demo_not_delivered` until a real channel is
  connected and confirms delivery.
- **Appointment booking.** Real overlap check (409 on clash), past dates
  rejected (400), reschedule and cancel endpoints, lead stage moves to
  "Appointment scheduled" on booking and back to "Follow-up required"
  on cancellation. Stored internally; external calendar sync is labelled
  unavailable until Google Calendar is connected.
- **Pipeline.** New, Contacted, Qualified, Hot, Warm, Cold, Follow-up
  required, Appointment scheduled, Under contract, Closed, Lost or
  archived, with sample/real counts.
- **Knowledge base.** 10 starter files plus per-user sources you add
  (`POST /api/kb`), searched by the agent and cited as starter-guide or
  your-knowledge-base. If the answer is not in the KB, it says so.
- **Integrations.** 24 connectors from the master prompt (Gmail, Google
  Calendar, WhatsApp, Facebook, Messenger, Instagram, LinkedIn,
  GoHighLevel, HubSpot, Salesforce, Zoho CRM, Pipedrive, Slack, Zoom,
  Calendly, Stripe, Paystack, Flutterwave, Twilio SMS, SendGrid, Zapier,
  Make, Zillow, Realtor). All are honestly `not_connected`. Connect
  returns 501 with the exact setup each provider needs; nothing is
  simulated. Priority: Gmail, Google Calendar, WhatsApp, Paystack, Twilio.
- **AI.** Built-in rule-based agent only, labelled "Built-in agent".
  `GET /api/ai/status` reports `live_ai: false`. The provider interface
  lives in `app/ai.py`: to add a live provider, implement `AIProvider`,
  set `WAP_AI_PROVIDER` and `WAP_AI_API_KEY` as server environment
  variables, and register it. No OpenAI call, no API-key field in the
  frontend, no key is ever pasted in chat.
- **Trial and price.** 3-day unlimited trial, no card. Then $27/month Pro,
  or a free plan forever: **5 agent replies / day, 2 outreach / day,
  0 appointments / day**, 2–3 accounts. Limits are enforced server-side
  per user (402 paywall at the limit, with remaining usage and reset
  time). Real billing is Paystack, USD **$27.00 = 2700 cents**, currency
  `"USD"` (NOT NGN 27,000 and NOT NGN 2,700,000). See "Paystack
  subscription (v2.3)" below. The old `POST /api/upgrade` demo checkout
  still exists and still takes no money and changes no plan.
- **API keys.** Create a key and it is shown once, with a copy warning.
  Only a SHA-256 hash plus prefix and last 4 are stored. Revoke is instant.

## How to run

```bash
cd wholesale-ai-partners-python
./run.sh
```

Then open http://127.0.0.1:8000 — register an account first (email + a
password of at least 8 characters). The SQLite database (`app/data.db`)
is created on first run. A new account starts empty: no sample leads are
added unless the user turns sample data on in Settings, which adds the
six clearly labelled SAMPLE leads for a tour. `run.sh` creates a virtualenv
(`.venv`), installs the requirements, and starts uvicorn with reload. Python 3.11+ required.

Manual run, without the script:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Environment variables: `WAP_DB_PATH` (database file, default
`app/data.db`), `WAP_ALLOW_TEST_ACTIVATE=1` (enables the test-only
Pro activation endpoint; never set on a real server),
`WAP_AI_PROVIDER` / `WAP_AI_API_KEY` (live AI provider, see `app/ai.py`),
`WAP_GOOGLE_CLIENT_ID` / `WAP_GOOGLE_CLIENT_SECRET` (Gmail OAuth client,
see `app/gmail.py`), `WAP_GOOGLE_REDIRECT_URI` (Gmail callback, default
`http://127.0.0.1:8000/api/integrations/gmail/callback`),
`WAP_TOKEN_SECRET` (key for stored Gmail tokens; otherwise a local
`app/.token_key` file is generated), `WAP_GMAIL_TEST_TRANSPORT=1`
(test-only fake Gmail transport, for the test suite only),
`WAP_PAYSTACK_SECRET_KEY` / `WAP_PAYSTACK_PLAN_CODE` /
`WAP_PAYSTACK_WEBHOOK_SECRET` / `WAP_PUBLIC_URL` (Paystack, see below),
`WAP_PAYSTACK_CURRENCY` (must be `"USD"`) and `WAP_PAYSTACK_AMOUNT_MINOR`
(must be `2700`), `WAP_PAYSTACK_TEST_TRANSPORT=1` (test-only fake
Paystack transport, for the test suite only, also requires
`WAP_ALLOW_TEST_ACTIVATE=1`).

## Tests

```bash
python3 test_api.py
```

Starts the real server on port 8001 with a fresh database and runs
460 checks over HTTP: auth and isolation, sample-data opt-in/opt-out,
the six sample scores, qualification consistency, manual-score
protection, chat and KB citations, chat request-id idempotency and
fast-consecutive-message ordering, trial truth (genuine dates, no
resurrection, Pro never expires after 3 days), follow-up
duplicate/opt-out/scheduler behaviour, appointment double-booking /
reschedule / cancel, sample-lead send and booking blocks, the 24
integrations, free-plan limits (5/2/0), demo upgrade, Paystack
subscription (initialize / callback / webhook signature / idempotency /
cancel / wrong-plan / wrong-customer, test transport only), and
persistence after a server restart. Last run: **460 passed, 0 failed**
(2026-12-01, v2.7.0). A v9 database was also migrated by hand and
verified: schema v10 applies, rows preserved, new table and column
created.

## API (all under `/api/`, auth required except health and auth)

| Endpoint | What it does |
|---|---|
| `GET /api/health`, `GET /api/ai/status` | Health, AI provider status (builtin, live_ai false) |
| `POST /api/auth/register`, `/api/auth/login`, `/api/auth/logout`, `GET /api/auth/me` | Accounts, Bearer sessions |
| `GET /api/plan` | Plan, genuine trial start/expiry dates, days and hours left, billing period, usage today, remaining free usage, reset time |
| `POST /api/settings/sample-data` | Turn sample data on/off for the caller's account only. On adds the six SAMPLE leads; off deletes them. |
| `POST /api/chat` | Chat. Body `{"text": "...", "conversation_id": 1, "request_id": "uuid"}`. The same request_id is never processed twice. |
| `GET /api/chat/{conversation_id}`, `GET /api/conversations` | Chat history, conversation list |
| `GET /api/leads`, `POST /api/leads`, `GET/PATCH /api/leads/{id}` | List / add / update leads (filters: sample, q, stage, tier, needs_attention) |
| `POST /api/leads/{id}/qualify`, `POST /api/leads/{id}/score` | BANT score a lead / manual score with reason |
| `POST /api/leads/seed-samples` | Ensure the six SAMPLE leads in your account |
| `GET /api/pipeline` | Leads grouped by stage, with sample/real stats |
| `GET /api/followups`, `POST /api/followups/generate/{lead_id}`, `POST /api/followups/{id}/approve`, `POST /api/followups/send`, `POST /api/followups/run-scheduler` | Follow-up drafts, approval, sending, scheduler |
| `GET /api/appointments`, `POST /api/appointments`, `POST /api/appointments/{id}/reschedule`, `POST /api/appointments/{id}/cancel` | Book (409 on overlap), reschedule, cancel |
| `GET /api/kb`, `POST /api/kb`, `DELETE /api/kb/{id}` | Knowledge base search, add, remove |
| `GET /api/integrations`, `GET /api/integrations/{id}/setup-info`, `POST /api/integrations/{id}/connect` (501 until set up), `/disconnect` | 24-connector framework |
| `GET /api/keys`, `POST /api/keys`, `POST /api/keys/{id}/revoke` | API keys, show-once |
| `POST /api/upgrade` | Demo checkout only, no real money, plan unchanged |
| `POST /api/subscription/paystack/initialize`, `GET /api/subscription/paystack/callback?reference=...`, `POST /api/subscription/paystack/webhook`, `GET /api/subscription/status`, `POST /api/subscription/paystack/cancel`, `GET /api/integrations/paystack/setup-info` | Paystack $27/month (USD 2700 cents). Pro only after a verified transaction or a signed, re-verified webhook; never from a frontend success message |

Try it with curl (server running, after registering):

```bash
curl http://127.0.0.1:8000/api/health
TOKEN=$(curl -s -X POST http://127.0.0.1:8000/api/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"email":"you@example.com","password":"choose-a-strong-password","name":"You"}' \
  | python3 -c "import sys,json;print(json.load(sys.stdin)['token'])")
curl http://127.0.0.1:8000/api/leads -H "Authorization: Bearer $TOKEN"
curl -X POST http://127.0.0.1:8000/api/chat -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"text": "Show my hot leads"}'
```

## Demo limits, stated honestly

- No real money yet: `POST /api/upgrade` is a demo checkout. The real
  Paystack flow is implemented in code (v2.3, see below) but **no live
  Paystack account, no live key, and no real payment have been verified**:
  the test suite uses a clearly labelled test transport only.
- No live provider OAuth: every connector is `not_connected`. Real OAuth
  needs app credentials and App Review / Business Verification per platform.
- No real AI model: the assistant is a deterministic rule-based engine.
  It scores in code, searches the knowledge base by keyword, and drafts
  from templates. The provider interface in `app/ai.py` is ready for a
  live model once credentials exist.
**Gmail (v2.2).** Real OAuth + inbox + send are implemented for
isaiahadebayo53@gmail.com (see "What v2.2 added" above), but no live
Google consent has happened yet, so no real Gmail send has been confirmed.
When Gmail is not connected, follow-up "send" is recorded as
`demo_not_delivered` until a channel is connected and confirms it.
- Single-server SQLite. For many wholesalers, move to Postgres with the
  same per-user schema, plus a real job queue for follow-ups.

## Paystack subscription (v2.3.1)

**Price, fixed:** USD **$27.00 per month = 2700 cents**, currency `"USD"`.
This is NOT NGN 27,000 and NOT NGN 2,700,000. Paystack's API takes the
amount in the smallest unit of the currency, so USD $27.00 is 2700. The
server decides the amount and currency on every call; the frontend never
sends a price, and the env vars `WAP_PAYSTACK_CURRENCY` (must be `"USD"`)
and `WAP_PAYSTACK_AMOUNT_MINOR` (must be `2700`) refuse any other value.

**Flow:** Upgrade page -> `POST /api/subscription/paystack/initialize`
returns a Paystack `authorization_url` and a reference (`wap-<user_id>-<random>`)
and stores a pending payment. The user pays on Paystack's checkout page.
Paystack redirects to `GET /api/subscription/paystack/callback?reference=...`,
which verifies the transaction with Paystack's API and only then activates
Pro, after checking status `success`, amount `2700`, currency `USD`, and
that the customer email matches the logged-in account. Any mismatch returns
402 and the plan does not change. Paystack webhooks go to
`POST /api/subscription/paystack/webhook`: the signature is verified first
(new `Paystack-Signature` `t=...,v1=...` HMAC-SHA512, 300 s tolerance, or
the deprecated `x-paystack-signature`), 401 if invalid, then
`charge.success` is re-verified with the API before any plan change.
Processing is idempotent by payment reference (UNIQUE), so a duplicate
webhook delivery never creates a second payment. `subscription.disable`
downgrades the plan to free (only if that subscription was the active one);
a failed payment is recorded but never downgrades an active paid period;
`subscription.not_renew` marks the subscription non-renewing. `subscription.create`
does NOT grant Pro on the webhook payload alone: the subscription is fetched
from Paystack and must verify as active, amount 2700, currency USD, or it is
recorded as pending with no plan change. Cancel uses the subscription's
`email_token` (stored at activation, fetched from Paystack if missing), never
the card authorization code, which Paystack's disable endpoint rejects. A paid
period whose `current_period_end` has passed is downgraded to free on the next
authenticated request, so a missed expiry webhook cannot keep Pro forever.
The demo `POST /api/upgrade` endpoint never grants Pro.

**What the owner must do (no secrets in chat or in the repo):**
1. In the Paystack dashboard, create a plan: name `Wholesale AI Partners Pro`,
   amount `2700`, currency `USD`, interval `monthly`. Copy its plan code (`PLN_...`).
2. Confirm **USD charging and USD settlement are enabled** on the Paystack
   account in the Paystack dashboard. If USD is not enabled, Paystack will
   reject USD transactions. The app cannot enable this. USD settlement in
   Nigeria is a Paystack public pilot: international cards settle in naira by
   default; USD payout needs a **Zenith Bank USD domiciliary account** added
   in Paystack Settings (reviewed within 24 hours), settles T+2, and USD
   charges cost 3.9%. International payments must be requested in the
   dashboard (response within 48 working hours) after business activation.
   A Paystack Starter Business has a lifetime USD collections limit of
   USD 5,000; upgrade to Registered Business to remove it. Without a Zenith
   USD domiciliary account, customers can still be charged USD but the money
   settles in naira, converted by Paystack.
3. Settings > API Keys & Webhooks: copy the secret key (`sk_test_...` first,
   `sk_live_...` only for real payments) and set the webhook URL to
   `<public-url>/api/subscription/paystack/webhook`. Copy the webhook secret (`whsec_...`).
4. Set server env vars `WAP_PAYSTACK_SECRET_KEY`, `WAP_PAYSTACK_PLAN_CODE`,
   `WAP_PAYSTACK_WEBHOOK_SECRET`, `WAP_PUBLIC_URL`, restart, then test with a
   Paystack test card before switching to the live key.
5. Exact steps are also returned by `GET /api/integrations/paystack/setup-info`
   (no secrets in the response).

**Not verified live:** no live Paystack account exists here, no live key was
used, no real payment was processed. The test suite uses the test transport
(`WAP_ALLOW_TEST_ACTIVATE=1` + `WAP_PAYSTACK_TEST_TRANSPORT=1`) with canned
responses; webhook signature verification is real even in tests. A live
test-card payment on the deployed server is still required before real
customers are charged.

## Files

```
wholesale-ai-partners-python/
  README.md            this file
  requirements.txt     fastapi, uvicorn, pydantic
  run.sh               create venv, install, start server
  test_api.py          241 end-to-end checks over HTTP (fresh DB, port 8001)
  app/
    main.py            FastAPI app v2.3: auth, leads, scoring, follow-ups,
                       appointments, pipeline, KB, integrations, plan/limits, Gmail, Paystack
    ai.py              AI provider interface (builtin only, live AI not connected)
    gmail.py           Real Gmail connector (OAuth 2.0, encrypted token storage,
                       inbox read, send) for isaiahadebayo53@gmail.com
    paystack.py        Real Paystack connector (USD $27 = 2700 cents, verified
                       transactions, signed webhooks, test transport only in tests)
    integrations.py    24-connector catalog with honest setup requirements
    scheduler.py       Follow-up due/overdue job logic (never sends)
    kb/*.md            10 starter knowledge-base files
    static/index.html  ChatGPT-like frontend (login/register, sidebar, chat,
                       composer, settings, pipeline, connectors, upgrade)
    data.db            SQLite database, created on first run (gitignored)
```
