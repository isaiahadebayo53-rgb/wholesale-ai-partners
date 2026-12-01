# Wholesale AI Partners — Audit Repair Report, 2026-12-01 (v2.7.0)

Audit, repair, and production-readiness upgrade of the existing Python
app at `~/workspace/wholesale-ai-partners-python/` (FastAPI + SQLite).
Branch: `audit-repair-v2.7`, based on `live-providers-v2.6` (PR #6's head,
commit `11709a1c`), so the PR diff is the audit repair only. Draft PRs
#5 v2.4.0 and #6 v2.6.0 are open, NOT merged. Merge PR #6 first, then
this; merging this PR before PR #6 would also bring PR #6's content
into main. Price unchanged: **$27/month**. No merge, no deploy, no paid
resources, no live secrets set.

## What was wrong, with actual causes and files

### 1. Marcus Bennett showed up because registration seeded sample leads into every account
- **Cause:** `app/main.py`, `api_register` called `seed_sample_leads(conn, user_id)`
  unconditionally. Every new user started with the six SAMPLE leads,
  including Marcus Bennett (92, Hot) and Denise Carter (86, Hot).
- **Cause:** the chat rule engine (`_rule_engine` in `app/main.py`) queried
  `WHERE user_id=? AND tier='Hot'` with **no `sample=0` filter** in the
  hot-leads, deal/MAO, and qualify branches. So "Show my hot leads"
  answered with Marcus and Denise for a brand-new user with no real leads,
  "Price this deal" priced Marcus's house as if it were the user's deal,
  and "Qualify a seller" scored and mutated a sample lead as if real.
- **Cause:** `_dashboard_data` in `app/main.py` joined follow-ups and
  appointments to leads with no sample filter, so sample follow-ups and
  sample appointments could reach Today actions and counts.
- **Cause:** leads were created with score NULL (`api_add_lead` inserted
  `NULL, NULL` for score/tier). A real lead was invisible to "Show my hot
  leads", Today, and the pipeline until someone explicitly pressed
  Qualify, even when its BANT answers made it Hot.

### 2. Fast typing could double-process a message and a delayed reply could land on the wrong message
- **Cause (backend):** `POST /api/chat` in `app/main.py` had no client
  request id and no idempotency. Double-clicking Send inserted two user
  messages, generated two replies, and bumped usage twice.
- **Cause (frontend):** `app/static/index.html`, `sendChat` used a single
  global `thinking` element id, no request id, no AbortController, no
  in-flight guard, and the Send button was never disabled. It used
  `v.innerHTML += ...`, which re-parses the whole chat DOM (destroying
  element references), and `document.getElementById('thinking')` could
  resolve to a stale element from an earlier message. `loadChat` reloaded
  whole history, `addRecent` always reset `conv='main'`, `newChat` made
  `main-<timestamp>` titles, and Search opened conversations by title
  string instead of id, so two chats with the same title collided.
- **Cause:** `GET /api/chat/{conversation}` returned `[]` for another
  user's conversation id instead of 404, hiding an ownership failure.

### 3. Live AI had no user data at all
- **Cause:** `app/ai.py`, `_system_prompt` and `LiveProvider.generate`
  sent only the system prompt and the user text. No leads, appointments,
  follow-ups, or plan were passed, so a configured live provider could
  only answer generically or invent. And `api_chat` tried live AI first
  for every message, including data questions ("Show my hot leads") that
  must come from the database exactly.

### 4. Trial could resurrect, and the frontend had to guess plan state
- **Cause:** `app/main.py`, `plan_state` returned trial whenever
  `days_left > 0` regardless of the stored plan. A user whose plan was
  'free' (cancelled or expired Pro) inside the original 3-day window was
  shown as trial again, with trial entitlements.
- **Cause:** `/api/plan` and `usage_response` exposed no trial start date,
  expiry date, remaining time, billing period, or remaining free usage,
  so the UI could only show "N day(s) left" and could not show when the
  trial actually ends.

### 5. Defence-in-depth gaps in ownership checks
- `api_get_lead` and `_lead_brief` in `app/main.py` read `lead_history`
  with `WHERE lead_id=?` and no `user_id` filter (ownership was checked
  first, but the query itself was unscoped).
- `api_send_followup`, `api_gmail_send`, the calendar re-sync path, and
  appointment cancel read the lead by id only.
- Follow-up dedupe checks (`api_gen_followups`, `api_gen_nurture`) had no
  user scope.
- `app/live.py`, `lead_opted_out` took only a lead id.
- `api_messaging_opt_out` updated `opt_out` by lead id only.
- Paystack: `_activate_pro` updated a subscription row by code regardless
  of its `user_id`, and the `subscription.create` webhook fetched the
  subscription from Paystack and checked amount/currency/status but did
  NOT verify the fetched subscription's customer email matched the user,
  so a subscription for another customer could grant this user Pro.

### 6. Sample leads could be acted on as if real
- Nothing blocked sending a follow-up, an SMS/WhatsApp message, or
  booking an appointment for a sample lead. A sample lead in the
  Follow-ups or Appointments view could be approved, sent, or booked.

## What changed

### `app/main.py` (v2.7.0, schema 10)
- **Registration no longer seeds samples.** `api_register` creates an
  empty account. New endpoint `POST /api/settings/sample-data`
  `{enabled}` is the only way samples enter an account: on seeds the six
  SAMPLE leads (idempotent) and records `users.sample_data_enabled`;
  off deletes the user's sample leads and everything attached to them
  (follow-ups, appointments, notes, history, outbound log, e-sign
  envelopes). Real leads are never touched. `POST /api/leads/seed-samples`
  now sets the same flag. `user_dict` exposes `sample_data_enabled`.
- **Rule engine is real-only.** Hot-leads, deal/MAO, and qualify branches
  all filter `sample=0`. Empty states are honest: no real leads yet ->
  "You have not added any leads yet..."; real leads but none Hot ->
  "You have N real lead(s) but none of them is Hot yet."
- **Dashboard is real-only.** `_dashboard_data` follow-up and appointment
  joins filter `l.sample=0`.
- **Leads are scored at creation.** `api_add_lead` computes the
  deterministic BANT score/tier at insert (same scorer as the seeds and
  `/qualify`) and returns it. Manual overrides still win later.
- **Chat idempotency.** `ChatIn` accepts `request_id`. New
  `chat_requests` table (schema v10). A request id is claimed with
  `INSERT OR IGNORE` first: a retry or double-click returns the stored
  reply without a second user message or usage bump; a concurrent
  duplicate gets 409 "already being processed, retry with the same
  request id". Paywall rejections release the claim.
- **Data questions use the rule engine; live AI gets real data.**
  `_is_data_question` routes hot leads, today, weekly report, onboarding,
  buyers, deal/MAO, qualify, follow-ups, appointments, and missed leads
  to the deterministic rule engine. A live provider only answers open
  questions, with `_live_ai_context` (real leads only, today's
  appointments, overdue follow-ups, plan) in its context.
- **Trial truth.** New `_trial_info` (started, expires, days left, hours
  left, expired flag). `plan_state` now: 'pro' stays Pro; 'trial' is a
  trial only while the window is open; 'free' is always free, even inside
  the original window, so a cancelled/expired plan never resurrects.
  `usage_response` adds `usage_remaining`, `billing_period` (trial dates,
  or the Pro subscription period), and the trial dates.
- **Ownership everywhere.** `lead_history` reads, follow-up/appointment/
  Gmail/calendar lead lookups, dedupe checks, and the opt-out update are
  all scoped by `user_id`. `GET /api/chat/{id}` returns 404 for another
  user's conversation (a not-yet-created conversation still returns `[]`,
  so a new chat shows the welcome screen).
- **Sample actions blocked.** Follow-up send, direct SMS/WhatsApp send,
  Gmail send with a follow-up, and appointment booking all return 409
  for a sample lead.
- **Paystack hardening.** `subscription.create` verifies the fetched
  subscription's customer email matches the account before any plan
  change. `_activate_pro` refuses to move a subscription code that
  belongs to another user, and scopes its update by `user_id`.
- Version bumped to 2.7.0, schema 10, health returns both.

### `app/ai.py`
- `_system_prompt` appends the caller's real data (real lead count,
  sample count excluded, hot leads with scores, next-24h appointments,
  overdue follow-ups, plan) with an explicit instruction to use only
  those facts and to say when a record is not listed. No lead that is
  not in the data may be named.

### `app/live.py`
- `lead_opted_out(conn, lead_id, user_id=None)` accepts the caller's
  user id so the check can be scoped to the authenticated user.

### `app/paystack.py`
- Test transport `fetch_subscription` gains a `-wrongcustomer` marker
  returning a different customer's email, mirroring the existing
  `-wrongplan` marker, so the new webhook email check is testable.

### `app/static/index.html`
- `sendChat` rewritten: one request id per message (retry reuses it),
  Send disabled while in flight, AbortController with a 60-second
  timeout, per-conversation in-flight tracking, replies rendered with
  DOM nodes (no `innerHTML +=`), a reply is only rendered while it is
  still the latest request for the conversation on screen, and a failed
  request shows a Retry button that reuses the same request id.
  `loadChat` guards against rendering after the user switched chats.
  Conversations open by id (`openConversation(id, title)`); Search and
  Recents use it. `refreshPlan` shows genuine trial dates and remaining
  free usage; Settings shows trial dates and a sample-data on/off
  toggle; Upgrade shows the trial status; Today shows a "You have no
  leads yet" card when there are no real and no sample leads; the
  booking confirmation reflects the actual calendar sync result.

### `test_api.py`
- Updated for the new behaviour (see Testing) and extended with a
  v2.7.0 audit section. Existing tests that used Marcus Bennett as a
  real lead now use a real "Appt Seller" lead for appointment tests;
  the scheduler test still uses Marcus only for follow-up drafts, which
  are labelled and never sent.

### `README.md`
- Version line, a "What v2.7.0 fixed" section, corrected "How to run"
  (accounts start empty), updated Tests section and API table.

## Testing

Run: `python3 test_api.py` (starts the real server on port 8001 with a
fresh database; standard library only).

- **460 passed, 0 failed** (was 384). Run twice; stable.
- New audit checks (v2.7.0 section) verify, over HTTP:
  - a new account starts empty with no sample leads, and the trial
    carries genuine start/expiry dates and a billing period;
  - an empty account's "Show my hot leads" and "Price this deal"
    answers name no sample lead and invent no price;
  - a retried request id returns the same reply, bumps usage once, and
    inserts only one user message;
  - two fast consecutive messages each get their own correct reply, in
    order, in history;
  - another user cannot read (404) or post into (404) the conversation;
  - sample opt-in adds six SAMPLE leads, the dashboard and weekly report
    still count zero real leads, hot leads stay real-only, and sample
    opt-out removes the samples;
  - a follow-up send (409) and an appointment (409) for a SAMPLE lead
    are blocked;
  - a plan set to 'free' inside the trial window stays free, and a trial
    started 10 days ago is free;
  - a Pro user does not expire after 3 days and sends 6 replies with no
    paywall;
  - the live-AI system prompt carries the real lead and the sample
    exclusion, and names no sample lead.
- Paystack: the new wrong-customer `subscription.create` webhook returns
  200 without granting Pro. Existing wrong-amount, wrong-currency,
  wrong-plan, duplicate-delivery, and bad-signature checks still pass.
- Migration: a simulated v9 database (schema_version rolled back to 9,
  `chat_requests` dropped, `sample_data_enabled` dropped) boots to
  schema 10 with the column and table created; health returns
  version 2.7.0, schema 10; frontend serves 200.
- Frontend: extracted script passes `node --check`.
- No test failed. No test claims a pass it did not run.

## What still requires real credentials or external configuration

Nothing new was added here; the same owner-side setup from v2.6.0
still applies, and no step below was done or faked:

- **Render deploy (blocked):** service creation is still blocked on
  Google sign-in verification for isaiahadebayo53@gmail.com (Tecno
  phone damaged). No service, public URL, or price is confirmed.
- **Live AI:** `WAP_AI_PROVIDER` + `WAP_AI_API_KEY` as server env vars.
  Until then the built-in agent answers; `live_ai` is false.
- **Real SMS:** Twilio account, number, US 10DLC registration,
  `TWILIO_SID` / `TWILIO_TOKEN` / `TWILIO_NUMBER`.
- **Real WhatsApp:** Meta Business account + WhatsApp Business app,
  phone number, permanent token, `WHATSAPP_TOKEN` /
  `WHATSAPP_PHONE_NUMBER_ID`.
- **Google Calendar:** Google Cloud OAuth client
  (`WAP_GOOGLE_CLIENT_ID` / `WAP_GOOGLE_CLIENT_SECRET`), then reconnect
  Gmail to grant the `calendar.events` scope.
- **Gmail:** Google Cloud OAuth client + one-click consent for
  isaiahadebayo53@gmail.com; after the Render URL is known, set
  `WAP_GOOGLE_REDIRECT_URI` to the real callback URL.
- **Property data:** Zillow Bridge API (approval required) or
  Realtor/RapidAPI account.
- **E-signatures:** DocuSign or PandaDoc account.
- **Live Paystack:** a Paystack account in the owner's name, plan
  "Wholesale AI Partners Pro" USD 2700 monthly, secret key + webhook
  secret; USD settlement needs a Zenith Bank USD domiciliary account.
  Until then, payments are test-transport only and no real money moves.
- **Production secret:** set `WAP_TOKEN_SECRET` in Render only (never in
  the repo or chat), or Gmail tokens are lost on redeploy.

## What remains unfinished

- Merge/deploy of this PR needs explicit owner approval naming the PR.
  Draft PRs #5 (v2.4.0) and #6 (v2.6.0) are still open and unmerged.
  This branch is stacked on PR #6's head, so merge PR #6 first; merging
  this PR first would also bring PR #6's content into main.
- The static preview artifact (`wholesale-ai-partners`) still shows the
  old seeded-sample behaviour; it is a superseded UI source and was not
  changed here.
- The test-transport Gmail inbox still contains canned seller replies
  that mention Marcus Bennett (clearly labelled test-only, never a real
  inbox). Real Gmail will show the user's own mail.
- The follow-ups list endpoint returns sample-lead drafts too (flagged
  with `lead_sample`); they can be drafted but never sent. The frontend
  could hide them; it does not yet.
- Live AI answers for open questions are only as good as the provider
  model; the rule engine remains the source of truth for the user's own
  records, and the prompt instruction is a guardrail, not a guarantee.
- Single-server SQLite + in-process scheduler (one instance only).
  Production scale would need Postgres + a job queue. No email
  verification / password-reset flow yet.

## Is the app actually ready for production?

**Not yet. Do not call it production-ready.** The code in this PR is
correct for what it covers (460 tests, 0 failed, migration verified),
and the audit's user-isolation, chat, trial, and payment-verification
defects are fixed in code. But the app is still not live anywhere: no
Render service exists, no public URL, no real Gmail, no live AI, no
real SMS/WhatsApp, no live Paystack, and no real payment has ever been
taken. The remaining work is owner-side configuration and a deploy
decision, not more code. Once deployed on Render with the credentials
above, the app works as a real product for the rule-based agent,
follow-ups, appointments, deal maths, and Paystack billing; live AI,
SMS, WhatsApp, calendar sync, property data, and e-signatures each
become real only when their own credentials are set.
