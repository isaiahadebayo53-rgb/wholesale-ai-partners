# Wholesale AI Partners — Static Demo

This folder now has a standalone static version of the app, so it can be
deployed on Vercel or Netlify with no backend and no build step.

## Files

- `index.html` — the whole app in ONE file (31 KB). ChatGPT-like sidebar
  and chat, 6 SAMPLE leads, BANT qualification (Hot 80-100, Warm 50-79,
  Cold under 50), Day 3/7/14 follow-ups, appointment booking with an
  overlap check, 24 connectors, Settings, Pipeline, API Keys (demo only),
  3-day free trial then $29/month, free plan 3 replies / 2 outreach /
  0 appointments per day. All logic is in-page JavaScript, data is saved
  only in the browser with localStorage. No API calls, no external
  dependencies, no real money, no real logins. Upgrade is a demo checkout.
- `vercel.json` — serves `index.html` for every route on Vercel.
- `python/` — the full Python + FastAPI backend version (the real app,
  runs locally with `./run.sh`, see `python/README.md`). Use that when
  you want a real server, database, and live payments.
- `wholesale-ai-partners-master-prompt.md` — the master prompt.
- `README.md` — the repo README.

## Deploy (static)

- Vercel: import this repo, no build command, no framework. It serves
  `index.html` at the root.
- Netlify: drag this folder in, or connect the repo with no build command,
  publish directory is the repo root.

## Honest limits

Static demo only. Connecting a platform is a saved state in the browser,
not a real Google / Meta sign-in. The assistant is a rule-based engine,
not a live AI model. No real money is taken.
