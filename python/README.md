# Wholesale AI Partners — Python version

A working Python + FastAPI build of Wholesale AI Partners, from the master
prompt at `~/workspace/client-acquisition/wholesale-ai-partners-master-prompt.md`
(also in the GitHub repo `isaiahadebayo53-rgb/wholesale-ai-partners`).

Public name: **Wholesale AI Partners** — AI agent for US real estate wholesalers.
Tagline: "Your AI agent qualifies seller leads, follows up, and books
appointments, so no lead is lost."

## What it does

- **Chat first, like ChatGPT.** Dark narrow sidebar (New Chat, Search, Library,
  Recents, Pipeline, Leads, Follow-ups, Appointments, Connect Accounts,
  API Keys, Upgrade), centre chat with "What can I help with?" and 4 chips
  (Qualify a seller, Draft a follow-up, Book an appointment, Show my hot leads),
  one rounded "Ask anything" composer. No dashboard cards on the home screen.
- **Qualification, BANT, scored in code.** Fixed fields (motivation, timeline,
  condition, price, decision maker, address, name, phone). Hot 80–100,
  Warm 50–79, Cold under 50, with a reason and a next action.
  Try in chat: `Qualify a seller` or `Show my hot leads`.
- **Follow-up Day 3 / 7 / 14.** Proof → Promise → Ask drafts, draft-first,
  approve before sending, Sent log. Generate from Pipeline, send from Follow-ups.
- **Appointment booking.** In-chat booking with a real overlap check
  (a booked slot cannot be double-booked, 409 if it clashes), reminders note,
  reschedule by booking a new time.
- **Pipeline.** New, Contacted, Qualified, Appointment Booked, Offer /
  Negotiation, Under Contract, Closed, Lost / Not Now. Moves by itself when a
  lead is qualified or booked.
- **Knowledge base (RAG, with citations).** 10 starter files in `app/kb/`
  (service and offer, qualification script, pricing rules, service area, FAQ,
  objections, follow-up cadence, booking rules, handoff rules, tone and
  compliance). Ask about price, trial, or service area in chat and the answer
  cites the file. If the answer is not in the knowledge base, it says so and
  offers a human handoff. It never invents a price, ARV, offer, or closing date.
- **Connectors as plugins.** 24 connectors in a searchable store
  (Gmail, Google Calendar, Facebook, WhatsApp, Instagram, LinkedIn, TikTok,
  GoHighLevel, Stripe, Paystack, Flutterwave, Supabase, Firebase, Twilio,
  SendGrid, Calendly, Cal.com, HubSpot, n8n, Zapier, OpenAI, Claude, Gemini,
  Mistral). Each has Install / Connect / Pause / Disconnect, plain-language
  scopes, and a status. LinkedIn is draft-plus-human-send only (no cold
  outreach via the official API). Instagram / TikTok auto-messaging is labelled
  API-verification-pending.
- **Gmail connect-to-chat fix.** After any connector connects, the app shows
  "connected" and takes you straight to the chat, with the account shown
  active above the composer. No refresh, no staying on the Connect page.
- **Trial and price.** 3-day unlimited trial, no card. Then $29/month unlimited,
  or a free plan forever: 3 agent replies / day, 2 outreach sends / day,
  0 appointments / day, 2–3 accounts. Limits are enforced server-side
  (the API returns a paywall at the limit, not just the UI). Usage and the
  trial countdown live only in Settings and as one small line under the
  composer. Upgrade is a demo checkout, no real money.
- **API keys.** Create a key and it is shown once, with a copy warning.
  Only a SHA-256 hash plus prefix and last 4 are stored. List is masked only.
  Revoke is instant. Pasting a key-shaped string in chat is blocked with
  "Do not paste keys in chat".
- **Settings modal.** General, profile, reply style, language (English US
  first), memory toggles, usage and billing.

## How to run

```bash
cd wholesale-ai-partners-python
./run.sh
```

Then open http://127.0.0.1:8000

`run.sh` creates a virtualenv (`.venv`), installs the requirements, and
starts uvicorn with reload. Python 3.11+ required. No other setup is needed;
the SQLite database (`app/data.db`) is created on first run and seeded with
6 clearly labelled SAMPLE leads (Hot inherited house in Houston, Warm tired
landlord in Atlanta, Cold price-checker in Phoenix, plus 3 more).

Manual run, without the script:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

## API (all under `/api/`)

| Endpoint | What it does |
|---|---|
| `GET /api/health`, `GET /api/plan` | Health, plan, trial days left, usage today |
| `POST /api/chat` | Chat. Body `{"text": "...", "conversation": "main"}` |
| `GET /api/chat/{conversation}` | Chat history |
| `GET /api/leads`, `POST /api/leads` | List / add leads |
| `POST /api/leads/{id}/qualify` | BANT score a lead |
| `GET /api/pipeline` | Leads grouped by stage |
| `GET /api/followups`, `POST /api/followups/generate/{lead_id}`, `POST /api/followups/send` | Follow-up drafts, approve and send |
| `GET /api/appointments`, `POST /api/appointments` | List / book (409 on overlap) |
| `GET /api/connectors`, `POST /api/connectors/{id}/connect`, `/disconnect`, `/pause` | Plugin connectors |
| `GET /api/keys`, `POST /api/keys`, `POST /api/keys/{id}/revoke` | API keys, show-once |
| `GET /api/kb?q=...` | Knowledge base search with citations |
| `POST /api/upgrade` | Demo upgrade to Pro ($29/month, no real money) |

Try it with curl (server running):

```bash
curl http://127.0.0.1:8000/api/health
curl -X POST http://127.0.0.1:8000/api/chat \
  -H 'Content-Type: application/json' \
  -d '{"text": "Show my hot leads"}'
curl -X POST http://127.0.0.1:8000/api/leads/1/qualify
```

## Demo limits, stated honestly

- No real money: Upgrade is a demo checkout. Stripe / Paystack / Flutterwave
  are connector cards only, not live payments.
- No live provider OAuth: connecting a platform is a simulated OAuth state
  in the app, not a real Google / Meta sign-in. Real OAuth needs app
  credentials and App Review / Business Verification per platform.
- No real AI model: the assistant is a deterministic rule-based engine.
  It scores in code, searches the knowledge base by keyword, and drafts
  from templates. Plug an OpenAI / Claude / Gemini key into the API Keys
  page and wire `app/main.py` `api_chat` to that provider to make it a
  live model (keys are stored hashed, never in code).
- No background scheduler: follow-ups are due-dated and sent by the user,
  not by a cron job. Add a scheduler (APScheduler / Celery) for Day 3/7/14
  auto-send.
- File reader is plain text (`.md` knowledge base). PDF / image reading
  needs a parser.
- Single-user SQLite demo. For many wholesalers, move to Postgres with
  per-user isolation (`user_id = auth.uid()`), as the master prompt specifies.

## Files

```
wholesale-ai-partners-python/
  README.md            this file
  requirements.txt     fastapi, uvicorn, pydantic
  run.sh               create venv, install, start server
  app/
    main.py            FastAPI app: chat, leads, scoring, follow-ups,
                       appointments, connectors, keys, KB, plan/limits
    kb/*.md            10 starter knowledge-base files
    static/index.html  ChatGPT-like frontend (sidebar, chat, composer,
                       settings modal, pipeline, connectors, upgrade)
    data.db            SQLite database, created on first run (gitignored)
```
