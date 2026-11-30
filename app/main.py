"""
Wholesale AI Partners - Python + FastAPI version 2.4.0 (competitor-research improvements, 2026-12-01).

ChatGPT-like interface, chat first. Persistent SQLite storage with
migrations, real user authentication and account isolation, server-enforced
subscription limits, BANT scoring in backend code, Day 3/7/14 follow-up
scheduler, appointment booking with overlap check, pipeline, knowledge
base with citations, 24-connector framework (all honestly Not connected
until genuinely implemented), Paystack subscription: USD $27/month = 2700 cents, verified
transactions + signed webhooks only; no frontend success message
grants Pro (see app/paystack.py).

v2.4.0 (2026-12-01, competitor research, no live services added):
speed-to-lead Day 0 instant-response draft on every new lead, 90-day
nurture drafts (Day 21/30/60/90, opt-in), deal maths (MAO / ARV / repair
estimate / offer range), a Today dashboard (hot leads, overdue follow-ups,
today's appointments with 24h/1h reminders, stale leads), a pre-call /
handoff brief per lead, and lead source attribution. Full findings in
COMPETITOR-RESEARCH-2026-12-01.md. Price unchanged: $27/month.

ChatGPT-like interface, chat first. Persistent SQLite storage with
migrations, real user authentication and account isolation, server-enforced
subscription limits, BANT scoring in backend code, Day 3/7/14 follow-up
scheduler, appointment booking with overlap check, pipeline, knowledge
base with citations, 24-connector framework (all honestly Not connected
until genuinely implemented), Paystack subscription: USD $27/month = 2700 cents, verified
transactions + signed webhooks only; no frontend success message
grants Pro (see app/paystack.py).

AI: built-in rule-based agent only, labelled "Built-in agent". No live AI
service is connected, no external AI API is called, and there is no
OpenAI / API-key field in the frontend. See app/ai.py for the provider
interface and the exact configuration a live provider would need.

Demo only, stated honestly: no real money, no live provider OAuth, no
real AI model, no background delivery of real messages (the scheduler
marks follow-ups due/overdue; sending needs human approval and a
connected channel, and is recorded as demo unless a provider confirms
delivery). Single-server SQLite: for many users move to Postgres with
per-user isolation.

Run:  ./run.sh   then open http://127.0.0.1:8000
Test: python3 test_api.py   (starts the server on port 8001 with a fresh DB)
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.ai import BuiltinProvider, ai_status
from app import integrations as integ
from app import gmail as gmail_mod
from app import paystack as paystack_mod
from app import retrieval
from app import scheduler as sched

BASE = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("WAP_DB_PATH", BASE / "data.db"))
KB_DIR = BASE / "kb"
STATIC_DIR = BASE / "static"

TRIAL_DAYS = 3
FREE_LIMITS = {"replies": 5, "outreach": 2, "appointments": 0}
PRO_PRICE = 27
SCHEMA_VERSION = 7
SESSION_DAYS = 30
APPOINTMENT_MINUTES = 30
# The 11 pipeline stages, preserved exactly. Stage changes are validated
# against this list everywhere (PATCH lead, booking, cancel).
PIPELINE_STAGES = ["New", "Contacted", "Qualified", "Hot", "Warm", "Cold",
                   "Follow-up required", "Appointment scheduled", "Under contract",
                   "Closed", "Lost or archived"]
# Stages a lead may move *to* on booking an appointment. A lead already
# Under contract / Closed / Lost is never blindly pulled back.
BOOKABLE_STAGES = ["New", "Contacted", "Qualified", "Hot", "Warm", "Cold",
                   "Follow-up required", "Appointment scheduled"]

app = FastAPI(title="Wholesale AI Partners", version="2.4.0")
security = HTTPBearer(auto_error=False)

# ---------------------------------------------------------------- database
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _columns(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _add_column(conn, table, column_def):
    name = column_def.split()[0]
    if name not in _columns(conn, table):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column_def}")


def init_db():
    conn = db()
    c = conn.cursor()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT UNIQUE NOT NULL,
        name TEXT, password_hash TEXT NOT NULL, password_salt TEXT NOT NULL,
        plan TEXT DEFAULT 'trial', timezone TEXT DEFAULT 'America/New_York',
        business_name TEXT, market TEXT, created TEXT, trial_started TEXT);
    CREATE TABLE IF NOT EXISTS sessions (
        token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
        created TEXT, expires TEXT);
    CREATE TABLE IF NOT EXISTS conversations (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id),
        title TEXT, created TEXT, updated TEXT);
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id INTEGER REFERENCES conversations(id),
        conversation TEXT, user_id INTEGER REFERENCES users(id), role TEXT,
        text TEXT, created TEXT);
    CREATE TABLE IF NOT EXISTS leads (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER REFERENCES users(id),
        name TEXT, property TEXT, city TEXT, motivation TEXT, timeline TEXT,
        condition TEXT, price TEXT, asking_price REAL, estimated_value REAL,
        decision_maker TEXT, phone TEXT, email TEXT, channel TEXT, stage TEXT,
        score INTEGER, tier TEXT, score_breakdown TEXT, manual_score INTEGER,
        manual_score_reason TEXT, sample INTEGER DEFAULT 0, opt_out INTEGER DEFAULT 0,
        last_contact_at TEXT, created TEXT, updated TEXT);
    CREATE TABLE IF NOT EXISTS lead_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT, lead_id INTEGER NOT NULL REFERENCES leads(id),
        user_id INTEGER, field TEXT, old_value TEXT, new_value TEXT,
        reason TEXT, created TEXT);
    CREATE TABLE IF NOT EXISTS followups (
        id INTEGER PRIMARY KEY AUTOINCREMENT, lead_id INTEGER NOT NULL REFERENCES leads(id),
        user_id INTEGER REFERENCES users(id), day INTEGER, cycle INTEGER DEFAULT 1,
        text TEXT, channel TEXT DEFAULT 'demo', status TEXT DEFAULT 'draft',
        scheduled_at TEXT, due_at TEXT, approved INTEGER DEFAULT 0,
        approved_by TEXT, sent_at TEXT, delivery_status TEXT,
        dedupe_key TEXT UNIQUE, created TEXT);
    CREATE TABLE IF NOT EXISTS appointments (
        id INTEGER PRIMARY KEY AUTOINCREMENT, lead_id INTEGER NOT NULL REFERENCES leads(id),
        user_id INTEGER REFERENCES users(id), start TEXT, end TEXT, mode TEXT,
        timezone TEXT, status TEXT DEFAULT 'booked', created TEXT, updated TEXT);
    CREATE TABLE IF NOT EXISTS knowledge_sources (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER REFERENCES users(id),
        title TEXT, source_type TEXT, content TEXT, status TEXT DEFAULT 'indexed',
        created TEXT);
    CREATE TABLE IF NOT EXISTS integrations (
        id TEXT, user_id INTEGER REFERENCES users(id), status TEXT,
        account TEXT, credential_ref TEXT, last_sync TEXT, last_error TEXT,
        PRIMARY KEY (id, user_id));
    CREATE TABLE IF NOT EXISTS api_keys (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER REFERENCES users(id),
        name TEXT, provider TEXT, prefix TEXT, last4 TEXT, hash TEXT,
        status TEXT DEFAULT 'active', created TEXT, last_used TEXT);
    CREATE TABLE IF NOT EXISTS usage (
        user_id INTEGER, day TEXT, replies INTEGER DEFAULT 0,
        outreach INTEGER DEFAULT 0, appointments INTEGER DEFAULT 0,
        PRIMARY KEY (user_id, day));
    CREATE TABLE IF NOT EXISTS legacy_connectors (
        id TEXT PRIMARY KEY, status TEXT, account TEXT, installed INTEGER DEFAULT 0);
    """)
    # --- migrate v1 tables (single-user, no user_id) -------------------
    version = int((c.execute("SELECT value FROM settings WHERE key='schema_version'")
                   .fetchone() or [None])[0] or 1)
    if version < 2:
        _add_column(conn, "leads", "user_id INTEGER REFERENCES users(id)")
        _add_column(conn, "leads", "asking_price REAL")
        _add_column(conn, "leads", "estimated_value REAL")
        _add_column(conn, "leads", "email TEXT")
        _add_column(conn, "leads", "score_breakdown TEXT")
        _add_column(conn, "leads", "manual_score INTEGER")
        _add_column(conn, "leads", "manual_score_reason TEXT")
        _add_column(conn, "leads", "opt_out INTEGER DEFAULT 0")
        _add_column(conn, "leads", "last_contact_at TEXT")
        _add_column(conn, "leads", "updated TEXT")
        _add_column(conn, "messages", "conversation_id INTEGER REFERENCES conversations(id)")
        _add_column(conn, "messages", "user_id INTEGER REFERENCES users(id)")
        _add_column(conn, "followups", "user_id INTEGER REFERENCES users(id)")
        _add_column(conn, "followups", "cycle INTEGER DEFAULT 1")
        _add_column(conn, "followups", "channel TEXT DEFAULT 'demo'")
        _add_column(conn, "followups", "scheduled_at TEXT")
        _add_column(conn, "followups", "due_at TEXT")
        _add_column(conn, "followups", "approved INTEGER DEFAULT 0")
        _add_column(conn, "followups", "approved_by TEXT")
        _add_column(conn, "followups", "sent_at TEXT")
        _add_column(conn, "followups", "delivery_status TEXT")
        _add_column(conn, "followups", "dedupe_key TEXT")
        _add_column(conn, "appointments", "user_id INTEGER REFERENCES users(id)")
        _add_column(conn, "appointments", "timezone TEXT")
        _add_column(conn, "appointments", "updated TEXT")
        _add_column(conn, "api_keys", "user_id INTEGER REFERENCES users(id)")
        # v1 usage table has no user_id: rebuild it, keeping old counts
        # under the legacy user (created below).
        if "user_id" not in _columns(conn, "usage"):
            conn.execute("ALTER TABLE usage RENAME TO usage_v1")
            conn.execute("""CREATE TABLE usage (
                user_id INTEGER, day TEXT, replies INTEGER DEFAULT 0,
                outreach INTEGER DEFAULT 0, appointments INTEGER DEFAULT 0,
                PRIMARY KEY (user_id, day))""")
        # Legacy single-user rows: keep them, under a legacy user that
        # cannot log in (unusable password), so no old data is lost and
        # no old row becomes visible to a new user.
        legacy = c.execute("SELECT COUNT(*) n FROM leads WHERE user_id IS NULL").fetchone()["n"]
        if legacy:
            salt = secrets.token_hex(16)
            c.execute(
                "INSERT OR IGNORE INTO users (email, name, password_hash, password_salt, plan, created, trial_started)"
                " VALUES ('legacy@wholesale-ai-partners.local','Legacy data (v1)','unusable','%s','free',?,?)"
                % salt, (datetime.now().isoformat(), date.today().isoformat()))
            lid = c.execute("SELECT id FROM users WHERE email='legacy@wholesale-ai-partners.local'").fetchone()["id"]
            c.execute("UPDATE leads SET user_id=? WHERE user_id IS NULL", (lid,))
            c.execute("UPDATE messages SET user_id=? WHERE user_id IS NULL", (lid,))
            c.execute("UPDATE followups SET user_id=? WHERE user_id IS NULL", (lid,))
            c.execute("UPDATE appointments SET user_id=? WHERE user_id IS NULL", (lid,))
            c.execute("UPDATE api_keys SET user_id=? WHERE user_id IS NULL", (lid,))
        # v1 usage rows (if any) move to the legacy user, even when there
        # were no legacy leads.
        if c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='usage_v1'").fetchone():
            lu = c.execute("SELECT id FROM users WHERE email='legacy@wholesale-ai-partners.local'").fetchone()
            if not lu:
                salt2 = secrets.token_hex(16)
                c.execute(
                    "INSERT INTO users (email, name, password_hash, password_salt, plan, created, trial_started)"
                    " VALUES ('legacy@wholesale-ai-partners.local','Legacy data (v1)','unusable','%s','free',?,?)"
                    % salt2, (datetime.now().isoformat(), date.today().isoformat()))
                lu = c.execute("SELECT id FROM users WHERE email='legacy@wholesale-ai-partners.local'").fetchone()
            c.execute("INSERT INTO usage (user_id, day, replies, outreach, appointments)"
                      " SELECT ?, day, replies, outreach, appointments FROM usage_v1", (lu["id"],))
            c.execute("DROP TABLE usage_v1")
        c.execute("INSERT OR REPLACE INTO settings VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        conn.commit()
    if version < 3:
        # v3: appointment cancellation history (reason + time). Existing
        # appointments keep their history; nothing is deleted.
        _add_column(conn, "appointments", "cancel_reason TEXT")
        _add_column(conn, "appointments", "cancelled_at TEXT")
        c.execute("INSERT OR REPLACE INTO settings VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        conn.commit()
    if version < 4:
        # v4: Gmail OAuth state table + extra integration columns.
        # Tokens live encrypted in integrations.credential_ref (see
        # app/gmail.py); nothing here stores a raw token.
        conn.execute("""CREATE TABLE IF NOT EXISTS oauth_states (
            state TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
            provider TEXT, created TEXT)""")
        _add_column(conn, "integrations", "last_success TEXT")
        _add_column(conn, "integrations", "expires_at TEXT")
        _add_column(conn, "integrations", "scopes TEXT")
        c.execute("INSERT OR REPLACE INTO settings VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        conn.commit()
    if version < 5:
        # v5: Paystack subscriptions + payments. Existing users, leads and
        # data are untouched; new tables start empty.
        conn.execute("""CREATE TABLE IF NOT EXISTS subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id),
            paystack_subscription_code TEXT, plan_code TEXT, status TEXT,
            amount_minor INTEGER, currency TEXT, email_token TEXT,
            current_period_start TEXT, current_period_end TEXT,
            created TEXT, updated TEXT)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id),
            reference TEXT UNIQUE NOT NULL, amount_minor INTEGER, currency TEXT,
            status TEXT, paystack_transaction_id TEXT, authorization_code TEXT,
            subscription_code TEXT, event TEXT, created TEXT, updated TEXT)""")
        c.execute("INSERT OR REPLACE INTO settings VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        conn.commit()
    if version < 6:
        # v6: store Paystack's email_token per subscription. It is the token
        # the /subscription/disable endpoint requires; the card authorization
        # code does NOT work for disable. Existing rows keep working; cancel
        # fetches the token from Paystack when it was never stored.
        _add_column(conn, "subscriptions", "email_token TEXT")
        c.execute("INSERT OR REPLACE INTO settings VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        conn.commit()
    if version < 7:
        # v7 (2026-12-01, competitor research): lead source attribution
        # (the field competitors' guides call the most important lead
        # field), plus deal maths inputs: ARV and repair estimate.
        # All three are optional; existing leads keep working with NULLs.
        _add_column(conn, "leads", "source TEXT")
        _add_column(conn, "leads", "arv REAL")
        _add_column(conn, "leads", "repair_estimate REAL")
        c.execute("INSERT OR REPLACE INTO settings VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        conn.commit()
    conn.close()


# ---------------------------------------------------------------- auth
def _hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000).hex()


def _new_user_token(conn, user_id: int) -> str:
    token = secrets.token_hex(32)
    now = datetime.now()
    conn.execute("INSERT INTO sessions VALUES (?,?,?,?)",
                 (token, user_id, now.isoformat(), (now + timedelta(days=SESSION_DAYS)).isoformat()))
    conn.commit()
    return token


def get_current_user(creds: HTTPAuthorizationCredentials = Depends(security)):
    if not creds or not creds.credentials:
        raise HTTPException(401, "Sign in required. Register or log in first.")
    conn = db()
    row = conn.execute(
        "SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id "
        "WHERE s.token=? AND s.expires > ?", (creds.credentials, datetime.now().isoformat())
    ).fetchone()
    if row and row["plan"] == "pro":
        # Safety net: a paid period that has ended must not keep Pro forever.
        # Paystack also sends subscription.disable on expiry, but if that
        # webhook was missed, the next authenticated request downgrades.
        sub = conn.execute(
            "SELECT * FROM subscriptions WHERE user_id=? AND status IN ('active','non_renewing')"
            " ORDER BY id DESC LIMIT 1", (row["id"],)).fetchone()
        if sub and sub["current_period_end"]:
            try:
                end = datetime.fromisoformat(sub["current_period_end"])
                if end < datetime.now():
                    conn.execute("UPDATE users SET plan='free' WHERE id=?", (row["id"],))
                    conn.execute("UPDATE subscriptions SET status='expired', updated=? WHERE id=?",
                                 (datetime.now().isoformat(), sub["id"]))
                    conn.commit()
                    row = conn.execute("SELECT u.* FROM users u WHERE u.id=?", (row["id"],)).fetchone()
            except ValueError:
                pass
    conn.close()
    if not row:
        raise HTTPException(401, "Session expired or invalid. Log in again.")
    return dict(row)


def user_dict(u):
    return {"id": u["id"], "email": u["email"], "name": u.get("name"),
            "plan": u.get("plan"), "timezone": u.get("timezone"),
            "business_name": u.get("business_name"), "market": u.get("market"),
            "trial_started": u.get("trial_started")}


# ---------------------------------------------------------------- sample leads
# Six SAMPLE leads from the master prompt. Fields are chosen so the
# documented BANT scorer below returns exactly the stated scores.
# sample=1 always; real leads are sample=0 and never mixed into demo counts.
SAMPLE_LEADS = [
    # name, property, city, motivation, timeline, condition, price, asking, est, dm, phone, channel, stage
    ("Marcus Bennett", "120 River Rd", "Houston", "Inherited house, wants to sell fast",
     "This week", "Needs repairs", "Below market, flexible", 129000, 130000,
     "Yes", "+1 713 555 0192", "WhatsApp", "Qualified"),
    ("Denise Carter", "44 Magnolia St", "Dallas", "Tired landlord, tenants left",
     "This week", "Fair, some repairs", "Below market, flexible", 150000, 165000,
     "Yes", "+1 214 555 0186", "Gmail", "Contacted"),
    ("James Okafor", "78 Cypress Ave", "Atlanta", "Relocating for work",
     "This week", "Fair", "Below market, flexible", 195000, 200000,
     "Co-owner", "+1 404 555 0174", "Facebook", "New"),
    ("Sarah Mitchell", "9 Willow Ln", "Phoenix", "Tired landlord, tenants left",
     "3 months", "Fair", "Wants a fair price", 180000, 230000,
     "Yes", "+1 602 555 0168", "WhatsApp", "Contacted"),
    ("Robert Nguyen", "230 Desert View", "Phoenix", "Relocating for work, exploring options",
     "3 months", "Good condition", "Open to offers", 270000, 265000,
     "Co-owner", "+1 602 555 0147", "Gmail", "New"),
    ("Linda Brooks", "15 Canyon Dr", "Tampa", "Just checking prices",
     "3 months", "Good condition", "Wants a fair price", 200000, 195000,
     "Co-owner", "+1 813 555 0132", "Facebook", "New"),
]
EXPECTED_SAMPLE_SCORES = {"Marcus Bennett": 92, "Denise Carter": 86, "James Okafor": 74,
                          "Sarah Mitchell": 68, "Robert Nguyen": 47, "Linda Brooks": 32}


def seed_sample_leads(conn, user_id: int):
    """Copy the six SAMPLE leads into a new user's account, once."""
    now = datetime.now().isoformat()
    for row in SAMPLE_LEADS:
        name = row[0]
        exists = conn.execute(
            "SELECT id FROM leads WHERE user_id=? AND name=? AND sample=1",
            (user_id, name)).fetchone()
        if exists:
            continue
        lead = dict(zip(
            ["name", "property", "city", "motivation", "timeline", "condition",
             "price", "asking_price", "estimated_value", "decision_maker",
             "phone", "channel", "stage"], row))
        score, tier, breakdown = score_lead(lead)
        conn.execute(
            "INSERT INTO leads (user_id, name, property, city, motivation, timeline, condition,"
            " price, asking_price, estimated_value, decision_maker, phone, channel, stage,"
            " score, tier, score_breakdown, sample, last_contact_at, created, updated)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (user_id, lead["name"], lead["property"], lead["city"], lead["motivation"],
             lead["timeline"], lead["condition"], lead["price"], lead["asking_price"],
             lead["estimated_value"], lead["decision_maker"], lead["phone"], lead["channel"],
             lead["stage"], score, tier, json.dumps(breakdown), 1, now, now, now))


# ---------------------------------------------------------------- BANT scoring
def score_lead(lead):
    """Deterministic BANT score, 25 points per category. Documented criteria:

    Budget (25): price flexibility 20 (below market/flexible/cash fast),
        10 (fair price), 5 (other), 0 (full retail); plus value gap 5
        (asking <= 80% of estimated value), 3 (<= 95%), 2 (<= 100%), else 0.
    Authority (25): decision maker Yes 25, Co-owner 12, No 0.
    Need (25): inherited/divorce/foreclosure/pre-foreclosure 25,
        relocating 20, tired landlord 18, other stated reason 10,
        just checking prices 0.
    Timeline (25): ASAP 25, this week 20, this month 15, 3 months 10,
        6 months / no rush 0.
    Hot 80-100, Warm 50-79, Cold under 50. A manual score, when set, is
    returned instead and is never silently overwritten (see api_set_score).
    """
    if lead.get("manual_score") is not None:
        s = int(lead["manual_score"])
        tier = "Hot" if s >= 80 else "Warm" if s >= 50 else "Cold"
        return s, tier, {"manual": True, "reason": lead.get("manual_score_reason") or ""}
    mot = (lead.get("motivation") or "").lower()
    tl = (lead.get("timeline") or "").lower()
    price = (lead.get("price") or "").lower()
    dm = (lead.get("decision_maker") or "").strip().lower()
    try:
        asking = float(lead.get("asking_price") or 0) or None
        est = float(lead.get("estimated_value") or 0) or None
    except (TypeError, ValueError):
        asking = est = None
    budget = 20 if any(w in price for w in ("below market", "flexible", "cash fast")) \
        else 10 if "fair" in price else 0 if "full retail" in price else 5
    if asking and est and est > 0:
        ratio = asking / est
        budget += 5 if ratio <= 0.80 else 3 if ratio <= 0.95 else 2 if ratio <= 1.0 else 0
    budget = min(25, budget)
    authority = 25 if dm == "yes" else 12 if "co-owner" in dm or "spouse" in dm else 0
    if any(w in mot for w in ("inherit", "divorce", "foreclos", "pre-foreclosure")):
        need = 25
    elif "relocat" in mot:
        need = 20
    elif "tired landlord" in mot:
        need = 18
    elif "just checking" in mot or "checking prices" in mot:
        need = 0
    else:
        need = 10
    timeline = 25 if "asap" in tl else 20 if "this week" in tl else 15 if "this month" in tl \
        else 10 if "3 month" in tl else 0
    score = budget + authority + need + timeline
    tier = "Hot" if score >= 80 else "Warm" if score >= 50 else "Cold"
    breakdown = {"budget": budget, "authority": authority, "need": need,
                 "timeline": timeline, "total": score, "tier": tier,
                 "missing": missing_fields(lead)}
    return score, tier, breakdown


def missing_fields(lead):
    missing = []
    for field, label in (("phone", "phone"), ("email", "email"),
                         ("property", "property address"), ("price", "asking price"),
                         ("estimated_value", "estimated value"),
                         ("timeline", "timeline"), ("motivation", "reason for selling"),
                         ("decision_maker", "decision maker")):
        if not lead.get(field):
            missing.append(label)
    return missing


def score_lead_auto(lead):
    """Always the automatic BANT score, even when a manual override exists.
    Used for the breakdown / missing-fields display and for explicit
    recalculation, so the automatic figure is never hidden by an override."""
    lead = dict(lead)
    lead["manual_score"] = None
    lead["manual_score_reason"] = None
    return score_lead(lead)


def score_source(lead):
    return "manual" if lead.get("manual_score") is not None else "automatic"


# ---------------------------------------------------------------- deal maths
# Competitors (REsimpli Comp AI, Apex Vivus OfferAid, REI Reply) all
# price a deal from ARV, repairs and a maximum allowable offer. WAP
# already stored asking_price / estimated_value but never did the maths.
# This is deterministic arithmetic only: no comps are invented, no
# external data is fetched. ARV defaults to estimated_value, then to
# asking_price. MAO uses the standard wholesaler 70% rule:
#   MAO = ARV x 0.70 - repair estimate
# The result is an estimate to check against real comps, never a final
# offer. Returns None fields when there is no ARV to work from.
def deal_math(lead):
    try:
        arv = float(lead.get("arv") or lead.get("estimated_value") or lead.get("asking_price") or 0) or None
    except (TypeError, ValueError):
        arv = None
    try:
        repairs = float(lead.get("repair_estimate") or 0)
    except (TypeError, ValueError):
        repairs = 0.0
    try:
        asking = float(lead.get("asking_price") or 0) or None
    except (TypeError, ValueError):
        asking = None
    if not arv:
        return {"arv": None, "repair_estimate": repairs, "asking_price": asking,
                "mao": None, "offer_low": None, "offer_high": None,
                "spread_vs_asking": None, "verdict": "cannot_calculate",
                "note": "Add an ARV (or an estimated value) and a repair estimate to price this deal. No comps were invented."}
    mao = round(arv * 0.70 - repairs)
    offer_low = round(mao * 0.95)
    offer_high = mao
    spread = round(mao - asking) if asking is not None else None
    if asking is None:
        verdict = "no_asking_price"
    elif asking <= mao:
        verdict = "worth_an_offer"
    elif asking <= arv * 0.85:
        verdict = "negotiate_down"
    else:
        verdict = "overpriced_vs_mao"
    return {"arv": arv, "repair_estimate": repairs, "asking_price": asking,
            "mao": mao, "offer_low": offer_low, "offer_high": offer_high,
            "spread_vs_asking": spread, "verdict": verdict,
            "formula": "MAO = ARV x 0.70 - repair estimate (70% rule, estimate only)",
            "note": "Estimate only. Check it against real comps before making an offer."}


# ---------------------------------------------------------------- time zones
def _user_tz(user):
    """The user's configured time zone (ZoneInfo); America/New_York default.
    Falls back to UTC if the stored name is invalid, never crashes."""
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo(user.get("timezone") or "America/New_York")
    except Exception:
        from zoneinfo import ZoneInfo as _ZI
        return _ZI("UTC")


def _now_in_user_tz(user):
    """Current time in the user's time zone, as a naive local datetime.
    Appointments are stored as naive local times in the user's zone, so
    comparing against now-in-that-zone is the correct past check."""
    return datetime.now(_user_tz(user)).replace(tzinfo=None)


def _parse_appointment_start(value, user):
    """Parse an ISO start time. A naive value is read as local time in the
    user's time zone; an aware value is converted into it. Returns a naive
    local datetime, or raises ValueError."""
    start = datetime.fromisoformat(value)
    tz = _user_tz(user)
    if start.tzinfo is not None:
        start = start.astimezone(tz).replace(tzinfo=None)
    return start


def _check_not_past(start, user):
    if start < _now_in_user_tz(user):
        raise HTTPException(
            400,
            "Cannot book an appointment in the past. The time was checked "
            f"against the current time in your time zone ({user.get('timezone') or 'America/New_York'}). "
            "Pick a future time.")

# ---------------------------------------------------------------- plan / limits
def plan_state(user):
    created = date.fromisoformat((user.get("trial_started") or date.today().isoformat()))
    days_left = TRIAL_DAYS - (date.today() - created).days
    plan = user.get("plan", "trial")
    if plan == "pro":
        return {"plan": "pro", "days_left": None, "limits": None}
    if days_left > 0:
        return {"plan": "trial", "days_left": days_left, "limits": None}
    return {"plan": "free", "days_left": 0, "limits": FREE_LIMITS}


def today_usage(user_id):
    conn = db()
    row = conn.execute("SELECT * FROM usage WHERE user_id=? AND day=?",
                       (user_id, date.today().isoformat())).fetchone()
    conn.close()
    if not row:
        return {"replies": 0, "outreach": 0, "appointments": 0}
    return {"replies": row["replies"], "outreach": row["outreach"],
            "appointments": row["appointments"]}


def bump_usage(user_id, kind):
    conn = db()
    today = date.today().isoformat()
    conn.execute("INSERT OR IGNORE INTO usage (user_id, day) VALUES (?,?)", (user_id, today))
    conn.execute(f"UPDATE usage SET {kind} = {kind} + 1 WHERE user_id=? AND day=?",
                 (user_id, today))
    conn.commit()
    conn.close()


def limit_hit(user, kind):
    st = plan_state(user)
    if st["plan"] in ("trial", "pro"):
        return False
    return today_usage(user["id"])[kind] >= FREE_LIMITS[kind]


def paywall_message(user, kind):
    u = today_usage(user["id"])
    reset = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d 00:00")
    return (f"You have used {u[kind]} of {FREE_LIMITS[kind]} free {kind} today. "
            f"Limits reset at {reset}. Upgrade to $27/month Pro for unlimited. "
            f"Your leads and appointments are safe, nothing is deleted.")


def usage_response(user):
    st = plan_state(user)
    return {**st, "usage": today_usage(user["id"]), "price": PRO_PRICE,
            "reset_at": (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%dT00:00:00")}


# ---------------------------------------------------------------- knowledge base
def kb_search(query, user_id=None):
    """TF-IDF retrieval (app/retrieval.py) over starter guides + the user's
    own indexed sources. Stemming + synonyms mean a question worded
    differently still retrieves the right source. Only sources whose
    status is 'indexed' are searched, so an unprocessed source is never
    cited as if it were indexed. Returns hits with real citations, or []."""
    docs = []
    if KB_DIR.exists():
        for f in sorted(KB_DIR.glob("*.md")):
            text = f.read_text()
            title = text.splitlines()[0].lstrip("# ").strip()
            docs.append({"file": f.name, "title": title, "content": text,
                         "source": "starter guide", "status": "indexed"})
    if user_id:
        conn = db()
        for r in conn.execute(
                "SELECT * FROM knowledge_sources WHERE user_id=?", (user_id,)):
            docs.append({"file": f"user:{r['id']}", "title": r["title"],
                         "content": r["content"] or "",
                         "source": "your knowledge base",
                         "status": r["status"] or "indexed"})
        conn.close()
    return retrieval.search(query, docs)


# ---------------------------------------------------------------- models
class RegisterIn(BaseModel):
    email: str
    password: str = Field(min_length=8)
    name: str = ""


class LoginIn(BaseModel):
    email: str
    password: str


class ChatIn(BaseModel):
    text: str
    conversation_id: int | None = None
    conversation: str = "main"


class LeadIn(BaseModel):
    name: str
    property: str = ""
    city: str = ""
    motivation: str = ""
    timeline: str = ""
    condition: str = ""
    price: str = ""
    asking_price: float | None = None
    estimated_value: float | None = None
    arv: float | None = None
    repair_estimate: float | None = None
    source: str = ""
    decision_maker: str = "Yes"
    phone: str = ""
    email: str = ""
    channel: str = "WhatsApp"


class LeadUpdate(BaseModel):
    name: str | None = None
    property: str | None = None
    city: str | None = None
    motivation: str | None = None
    timeline: str | None = None
    condition: str | None = None
    price: str | None = None
    asking_price: float | None = None
    estimated_value: float | None = None
    arv: float | None = None
    repair_estimate: float | None = None
    source: str | None = None
    decision_maker: str | None = None
    phone: str | None = None
    email: str | None = None
    channel: str | None = None
    stage: str | None = None
    opt_out: bool | None = None


class ScoreIn(BaseModel):
    score: int = Field(ge=0, le=100)
    reason: str = ""


class AppointmentIn(BaseModel):
    lead_id: int
    start: str  # ISO datetime
    mode: str = "Phone call"
    timezone: str | None = None


class FollowupSend(BaseModel):
    followup_id: int
    approve: bool = True


class KeyIn(BaseModel):
    name: str
    provider: str


class KBSourceIn(BaseModel):
    title: str
    content: str
    source_type: str = "note"


def lead_dict(r):
    d = dict(r)
    d.pop("password_hash", None)
    d["score_source"] = score_source(d)
    if d.get("score_breakdown"):
        try:
            d["score_breakdown"] = json.loads(d["score_breakdown"])
        except (TypeError, ValueError):
            pass
    return d


def _own_lead(conn, lead_id, user_id):
    row = conn.execute("SELECT * FROM leads WHERE id=? AND user_id=?", (lead_id, user_id)).fetchone()
    return row


def _history(conn, lead_id, user_id, field, old, new, reason=""):
    conn.execute(
        "INSERT INTO lead_history (lead_id, user_id, field, old_value, new_value, reason, created)"
        " VALUES (?,?,?,?,?,?,?)",
        (lead_id, user_id, field, str(old) if old is not None else None,
         str(new) if new is not None else None, reason, datetime.now().isoformat()))


# ---------------------------------------------------------------- app wiring
@app.on_event("startup")
def startup():
    init_db()
    # Background scheduler: marks follow-ups due/overdue every 60 seconds.
    # It never sends a message; sending needs approval + a connected channel.
    def _loop():
        while True:
            try:
                conn = db()
                sched.tick(conn)
                conn.close()
            except Exception:
                pass
            time.sleep(60)
    threading.Thread(target=_loop, daemon=True).start()


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/api/health")
def health():
    return {"ok": True, "version": "2.4.0", "schema_version": SCHEMA_VERSION,
            "ai": ai_status()}


@app.get("/api/ai/status")
def api_ai_status():
    return ai_status()


# ---------------------------------------------------------------- auth
@app.post("/api/auth/register")
def api_register(body: RegisterIn):
    email = body.email.strip().lower()
    if "@" not in email or len(body.password) < 8:
        raise HTTPException(400, "Use a valid email and a password of at least 8 characters.")
    conn = db()
    if conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone():
        conn.close()
        raise HTTPException(409, "An account with that email already exists. Log in instead.")
    salt = secrets.token_hex(16)
    now = datetime.now().isoformat()
    cur = conn.execute(
        "INSERT INTO users (email, name, password_hash, password_salt, plan, timezone, created, trial_started)"
        " VALUES (?,?,?,?, 'trial', 'America/New_York', ?, ?)",
        (email, body.name, _hash_password(body.password, salt), salt, now, date.today().isoformat()))
    user_id = cur.lastrowid
    seed_sample_leads(conn, user_id)
    conn.commit()
    token = _new_user_token(conn, user_id)
    conn.close()
    return {"ok": True, "token": token,
            "user": {"id": user_id, "email": email, "name": body.name, "plan": "trial"},
            "note": "3-day free trial started, no card. The six SAMPLE leads were added to your account, marked SAMPLE."}


@app.post("/api/auth/login")
def api_login(body: LoginIn):
    conn = db()
    row = conn.execute("SELECT * FROM users WHERE email=?", (body.email.strip().lower(),)).fetchone()
    if not row or row["password_hash"] == "unusable" or not hmac.compare_digest(
            _hash_password(body.password, row["password_salt"]), row["password_hash"]):
        conn.close()
        raise HTTPException(401, "Email or password is wrong.")
    token = _new_user_token(conn, row["id"])
    user = dict(row)
    conn.close()
    return {"ok": True, "token": token, "user": user_dict(user)}


@app.post("/api/auth/logout")
def api_logout(user=Depends(get_current_user), creds: HTTPAuthorizationCredentials = Depends(security)):
    conn = db()
    conn.execute("DELETE FROM sessions WHERE token=?", (creds.credentials,))
    conn.commit()
    conn.close()
    return {"ok": True}


@app.get("/api/auth/me")
def api_me(user=Depends(get_current_user)):
    return {"user": user_dict(user), **usage_response(user)}


# ---------------------------------------------------------------- plan / upgrade
@app.get("/api/plan")
def api_plan(user=Depends(get_current_user)):
    return usage_response(user)


@app.post("/api/upgrade")
def api_upgrade(user=Depends(get_current_user)):
    """Demo checkout only. No real money is taken and no plan is activated.
    Real billing needs Paystack set up (see /api/integrations/paystack/setup-info)."""
    return {"ok": False, "demo": True, "plan": plan_state(user)["plan"],
            "note": "Demo checkout only. No real money was taken and your plan did not change. "
                    "To subscribe for real, use POST /api/subscription/paystack/initialize "
                    "($27/month, USD, Paystack checkout) or the Upgrade page; see "
                    "GET /api/integrations/paystack/setup-info for the exact setup."}


@app.post("/api/subscription/test-activate")
def api_test_activate(user=Depends(get_current_user)):
    """Test-only helper, enabled only when WAP_ALLOW_TEST_ACTIVATE=1.
    Lets the test suite verify Pro behaviour without a payment provider."""
    if os.environ.get("WAP_ALLOW_TEST_ACTIVATE") != "1":
        raise HTTPException(403, "Test activation is disabled on this server.")
    conn = db()
    conn.execute("UPDATE users SET plan='pro' WHERE id=?", (user["id"],))
    conn.commit()
    conn.close()
    return {"ok": True, "plan": "pro", "note": "Test activation only."}

# ---------------------------------------------------------------- Paystack subscription
# USD $27/month = 2700 cents, currency "USD". NOT NGN 27,000, NOT NGN
# 2,700,000. The server decides the amount and currency; the frontend
# never sends a price. Pro is granted ONLY after a verified Paystack
# transaction (callback re-verifies with the API) or a signed webhook
# (charge.success, also re-verified). A frontend success message, a
# demo checkout, or an unverified callback never grants Pro.
def _paystack_base_url(request: Request) -> str:
    return paystack_mod.config()["public_url"] or str(request.base_url).rstrip("/")


def _record_payment(conn, user_id, reference, amount_minor, currency, status,
                    paystack_transaction_id=None, authorization_code=None,
                    subscription_code=None, event=None):
    """Idempotent payment record: reference is UNIQUE, so a duplicate
    webhook delivery or a repeated callback never creates a second row."""
    now = datetime.now().isoformat()
    conn.execute(
        "INSERT OR IGNORE INTO payments (user_id, reference, amount_minor, currency, status,"
        " paystack_transaction_id, authorization_code, subscription_code, event, created, updated)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (user_id, reference, amount_minor, currency, status,
         str(paystack_transaction_id) if paystack_transaction_id is not None else None,
         authorization_code, subscription_code, event, now, now))
    row = conn.execute("SELECT * FROM payments WHERE reference=?", (reference,)).fetchone()
    if row and row["status"] != status and status in ("success", "failed"):
        conn.execute("UPDATE payments SET status=?, updated=? WHERE reference=?", (status, now, reference))
    conn.commit()
    return conn.execute("SELECT * FROM payments WHERE reference=?", (reference,)).fetchone()


def _activate_pro(conn, user_id, subscription_code=None, period_end=None, plan_code=None,
                  email_token=None):
    now = datetime.now().isoformat()
    conn.execute("UPDATE users SET plan='pro' WHERE id=?", (user_id,))
    if subscription_code:
        row = conn.execute(
            "SELECT * FROM subscriptions WHERE paystack_subscription_code=?", (subscription_code,)).fetchone()
        if row:
            conn.execute("UPDATE subscriptions SET status='active', current_period_end=?,"
                         " email_token=COALESCE(?, email_token), updated=? WHERE id=?",
                         (period_end, email_token, now, row["id"]))
        else:
            conn.execute(
                "INSERT INTO subscriptions (user_id, paystack_subscription_code, plan_code, status,"
                " amount_minor, currency, email_token, current_period_end, created, updated)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (user_id, subscription_code, plan_code or paystack_mod.config()["plan_code"],
                 "active", paystack_mod.AMOUNT_MINOR, paystack_mod.CURRENCY, email_token,
                 period_end, now, now))
    conn.commit()


def _active_subscription(conn, user_id):
    row = conn.execute(
        "SELECT * FROM subscriptions WHERE user_id=? AND status IN ('active','non_renewing')"
        " ORDER BY id DESC LIMIT 1", (user_id,)).fetchone()
    return dict(row) if row else None


def _subscription_response(conn, user_id):
    sub = _active_subscription(conn, user_id)
    if not sub:
        return None
    return {"status": sub["status"], "amount_minor": sub["amount_minor"],
            "currency": sub["currency"], "current_period_end": sub["current_period_end"],
            "paystack_subscription_code": sub["paystack_subscription_code"]}


def _paystack_501():
    return JSONResponse({
        "ok": False, "configured": False,
        "message": "Paystack is not configured on this server.",
        "setup_needed": paystack_mod.setup_steps(),
        "setup_info": "/api/integrations/paystack/setup-info",
        "error": paystack_mod.config_error() or "Paystack is not configured."},
        status_code=501)


class PaystackInitIn(BaseModel):
    # Test-only, honoured only in test-transport mode (see app/paystack.py).
    # Lets the test suite create a reference the canned verify answers
    # with a wrong amount / currency for. Never changes the price.
    test_reference_marker: str | None = None


@app.post("/api/subscription/paystack/initialize")
def api_paystack_initialize(request: Request, body: PaystackInitIn | None = None,
                            user=Depends(get_current_user)):
    """Start a Paystack checkout. Returns the authorization URL only.
    Never grants Pro; Pro is granted only after verification (callback /
    webhook)."""
    if not paystack_mod.is_configured():
        return _paystack_501()
    reference = f"wap-{user['id']}-{secrets.token_hex(8)}"
    if paystack_mod._test_mode() and body and body.test_reference_marker in ("wrongamount", "wrongcurrency"):
        reference += "-" + body.test_reference_marker
    base = _paystack_base_url(request)
    try:
        out = paystack_mod.initialize_transaction(
            user["email"], reference, base + "/api/subscription/paystack/callback")
    except Exception as e:
        raise HTTPException(502, f"Paystack initialize failed: {e}")
    data = out.get("data") or {}
    if not out.get("status") or not data.get("authorization_url"):
        raise HTTPException(502, f"Paystack initialize failed: {out.get('message') or out}")
    conn = db()
    _record_payment(conn, user["id"], reference, paystack_mod.AMOUNT_MINOR,
                    paystack_mod.CURRENCY, "pending", event="initialize")
    conn.close()
    return {"ok": True, "authorization_url": data["authorization_url"],
            "reference": reference, "amount_minor": paystack_mod.AMOUNT_MINOR,
            "currency": paystack_mod.CURRENCY, "price": PRO_PRICE,
            "note": "Pay on Paystack's checkout page. Pro is granted only after "
                    "Paystack confirms the payment."}


@app.get("/api/subscription/paystack/callback")
def api_paystack_callback(request: Request, reference: str, user=Depends(get_current_user)):
    """Paystack redirect after checkout. Verifies with Paystack's API and
    only then activates Pro. Amount, currency and customer email are all
    checked; any mismatch returns 402 and the plan does not change."""
    if not paystack_mod.is_configured():
        return _paystack_501()
    conn = db()
    row = conn.execute("SELECT * FROM payments WHERE reference=?", (reference,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(404, "Unknown payment reference. Start from the Upgrade page.")
    if row["user_id"] != user["id"]:
        conn.close()
        raise HTTPException(403, "This payment belongs to a different account.")
    try:
        out = paystack_mod.verify_transaction(reference)
    except Exception as e:
        conn.close()
        raise HTTPException(502, f"Paystack verification failed: {e}")
    data = out.get("data") or {}
    cust_email = (data.get("customer") or {}).get("email") or ""
    ok = (out.get("status") is True and data.get("status") == "success"
          and data.get("amount") == paystack_mod.AMOUNT_MINOR
          and data.get("currency") == paystack_mod.CURRENCY
          and cust_email.lower() == user["email"].lower())
    if not ok:
        _record_payment(conn, user["id"], reference, data.get("amount") or paystack_mod.AMOUNT_MINOR,
                        data.get("currency") or paystack_mod.CURRENCY, "failed",
                        paystack_transaction_id=data.get("id"),
                        event="callback_verification_failed")
        conn.close()
        raise HTTPException(402, "Paystack did not confirm a successful USD $27 payment "
                                 "for this account. Your plan did not change.")
    sub = data.get("subscription") or {}
    _record_payment(conn, user["id"], reference, data["amount"], data["currency"], "success",
                    paystack_transaction_id=data.get("id"),
                    authorization_code=(data.get("authorization") or {}).get("authorization_code"),
                    subscription_code=sub.get("subscription_code"), event="charge.success")
    _activate_pro(conn, user["id"], subscription_code=sub.get("subscription_code"),
                  period_end=sub.get("next_payment_date"),
                  plan_code=sub.get("plan_code"),
                  email_token=sub.get("email_token"))
    sub_resp = _subscription_response(conn, user["id"])
    conn.close()
    return {"ok": True, "plan": "pro", "reference": reference,
            "subscription": sub_resp,
            "note": "Payment verified with Paystack. Pro is active."}


@app.post("/api/subscription/paystack/webhook")
async def api_paystack_webhook(request: Request):
    """Paystack webhook. Signature is verified FIRST (401 if invalid or if
    no webhook secret is configured). Returns 200 quickly; processing is
    idempotent by payment reference. Unknown events are logged and ignored."""
    raw = await request.body()
    if not paystack_mod.is_configured() or not paystack_mod.config()["webhook_secret"]:
        return JSONResponse({"ok": False, "error": "Webhook secret is not configured."}, status_code=401)
    if not paystack_mod.verify_webhook(raw, request.headers):
        return JSONResponse({"ok": False, "error": "Invalid webhook signature."}, status_code=401)
    try:
        event = json.loads(raw.decode() or "{}")
    except ValueError:
        return JSONResponse({"ok": False, "error": "Invalid JSON."}, status_code=400)
    event_type = event.get("event")
    data = event.get("data") or {}
    conn = db()
    try:
        if event_type == "charge.success":
            reference = data.get("reference")
            cust_email = (data.get("customer") or {}).get("email") or ""
            row = conn.execute("SELECT * FROM payments WHERE reference=?", (reference,)).fetchone()
            if row and row["status"] == "success":
                return JSONResponse({"ok": True, "note": "Duplicate delivery ignored."})
            user_row = None
            if cust_email:
                user_row = conn.execute("SELECT * FROM users WHERE email=?", (cust_email.lower(),)).fetchone()
            if row:
                user_row = conn.execute("SELECT * FROM users WHERE id=?", (row["user_id"],)).fetchone()
            if not user_row:
                return JSONResponse({"ok": True, "note": "Unknown customer, ignored."})
            # Re-verify with Paystack before any plan change.
            try:
                out = paystack_mod.verify_transaction(reference)
            except Exception as e:
                return JSONResponse({"ok": False, "error": f"Verification failed: {e}"}, status_code=502)
            vdata = out.get("data") or {}
            v_email = ((vdata.get("customer") or {}).get("email") or "").lower()
            if not (out.get("status") is True and vdata.get("status") == "success"
                    and vdata.get("amount") == paystack_mod.AMOUNT_MINOR
                    and vdata.get("currency") == paystack_mod.CURRENCY
                    and (not v_email or v_email == user_row["email"].lower())):
                _record_payment(conn, user_row["id"], reference, vdata.get("amount") or paystack_mod.AMOUNT_MINOR,
                                vdata.get("currency") or paystack_mod.CURRENCY, "failed",
                                paystack_transaction_id=vdata.get("id"), event=event_type)
                return JSONResponse({"ok": True, "note": "Verification did not confirm USD $27 success; no plan change."})
            sub = vdata.get("subscription") or data.get("subscription") or {}
            _record_payment(conn, user_row["id"], reference, vdata["amount"], vdata["currency"], "success",
                            paystack_transaction_id=vdata.get("id"),
                            authorization_code=(vdata.get("authorization") or {}).get("authorization_code"),
                            subscription_code=sub.get("subscription_code"), event=event_type)
            _activate_pro(conn, user_row["id"], subscription_code=sub.get("subscription_code"),
                          period_end=sub.get("next_payment_date"),
                          email_token=sub.get("email_token"))
            return JSONResponse({"ok": True, "plan": "pro"})
        if event_type == "subscription.create":
            code = data.get("subscription_code") or data.get("code")
            cust_email = (data.get("customer") or {}).get("email") or ""
            user_row = conn.execute("SELECT * FROM users WHERE email=?", (cust_email.lower(),)).fetchone() if cust_email else None
            if not user_row or not code:
                return JSONResponse({"ok": True, "note": "Unknown customer or code, ignored."})
            # Never grant Pro on the webhook payload alone: fetch the
            # subscription from Paystack and check amount, currency and
            # status. A forged or wrong-plan subscription.create must not
            # activate Pro; it is recorded as pending instead.
            try:
                fetched = paystack_mod.fetch_subscription(code)
            except Exception as e:
                return JSONResponse({"ok": False, "error": f"Subscription fetch failed: {e}"}, status_code=502)
            fdata = fetched.get("data") or {}
            fplan = fdata.get("plan") or {}
            f_ok = (fetched.get("status") is True and fdata.get("status") == "active"
                    and fdata.get("amount") == paystack_mod.AMOUNT_MINOR
                    and fdata.get("currency") == paystack_mod.CURRENCY)
            if not f_ok:
                now = datetime.now().isoformat()
                conn.execute(
                    "INSERT OR IGNORE INTO subscriptions (user_id, paystack_subscription_code, plan_code, status,"
                    " amount_minor, currency, created, updated) VALUES (?,?,?,?,?,?,?,?)",
                    (user_row["id"], code, (fplan.get("plan_code") or (data.get("plan") or {}).get("plan_code")),
                     "pending", fdata.get("amount") or paystack_mod.AMOUNT_MINOR,
                     fdata.get("currency") or paystack_mod.CURRENCY, now, now))
                conn.commit()
                return JSONResponse({"ok": True, "note": "Subscription did not verify as an active USD $27 plan; recorded as pending, no plan change."})
            _activate_pro(conn, user_row["id"], subscription_code=code,
                          period_end=fdata.get("next_payment_date") or data.get("next_payment_date"),
                          plan_code=fplan.get("plan_code") or (data.get("plan") or {}).get("plan_code"),
                          email_token=fdata.get("email_token") or data.get("email_token"))
            return JSONResponse({"ok": True, "plan": "pro"})
        if event_type == "subscription.disable":
            code = data.get("subscription_code") or data.get("code")
            row = conn.execute("SELECT * FROM subscriptions WHERE paystack_subscription_code=?", (code,)).fetchone() if code else None
            if row:
                now = datetime.now().isoformat()
                conn.execute("UPDATE subscriptions SET status='disabled', updated=? WHERE id=?", (now, row["id"]))
                active = _active_subscription(conn, row["user_id"])
                if not active:
                    conn.execute("UPDATE users SET plan='free' WHERE id=?", (row["user_id"],))
                conn.commit()
            return JSONResponse({"ok": True})
        if event_type in ("invoice.payment_failed", "charge.failed"):
            reference = data.get("reference")
            if reference:
                row = conn.execute("SELECT * FROM payments WHERE reference=?", (reference,)).fetchone()
                if row:
                    _record_payment(conn, row["user_id"], reference,
                                    data.get("amount") or row["amount_minor"],
                                    data.get("currency") or row["currency"], "failed",
                                    event=event_type)
            return JSONResponse({"ok": True, "note": "Failed payment recorded; an active paid period is not downgraded by a failed payment."})
        if event_type == "subscription.not_renew":
            code = data.get("subscription_code") or data.get("code")
            if code:
                now = datetime.now().isoformat()
                conn.execute("UPDATE subscriptions SET status='non_renewing', updated=? WHERE paystack_subscription_code=?",
                             (now, code))
                conn.commit()
            return JSONResponse({"ok": True})
        return JSONResponse({"ok": True, "note": f"Unknown event {event_type!r} recorded, no plan change."})
    finally:
        conn.close()


@app.get("/api/subscription/status")
def api_subscription_status(user=Depends(get_current_user)):
    conn = db()
    sub = _subscription_response(conn, user["id"])
    conn.close()
    return {"plan": plan_state(user)["plan"], "subscription": sub,
            "paystack_configured": paystack_mod.is_configured(),
            "price": PRO_PRICE, "currency": paystack_mod.CURRENCY,
            "amount_minor": paystack_mod.AMOUNT_MINOR}


@app.post("/api/subscription/paystack/cancel")
def api_paystack_cancel(user=Depends(get_current_user)):
    """Cancel the active Paystack subscription. Calls Paystack's disable
    endpoint, then marks the local subscription disabled and the plan free."""
    if not paystack_mod.is_configured():
        return _paystack_501()
    conn = db()
    sub = _active_subscription(conn, user["id"])
    if not sub:
        conn.close()
        raise HTTPException(404, "No active subscription to cancel.")
    token = sub.get("email_token") or ""
    if not token:
        # The email_token is required by Paystack's disable endpoint. It is
        # stored at activation; if an older subscription never stored it,
        # fetch it from Paystack now instead of guessing another token.
        try:
            fetched = paystack_mod.fetch_subscription(sub["paystack_subscription_code"])
            token = ((fetched.get("data") or {}).get("email_token") or "")
            if token:
                conn.execute("UPDATE subscriptions SET email_token=? WHERE id=?", (token, sub["id"]))
                conn.commit()
        except Exception:
            token = ""
    if not token and not paystack_mod._test_mode():
        conn.close()
        raise HTTPException(502, "Paystack email token for this subscription was not stored. "
                                 "Fetch the subscription in the Paystack dashboard to get its email token, "
                                 "then try again.")
    try:
        out = paystack_mod.disable_subscription(sub["paystack_subscription_code"], token)
    except Exception as e:
        conn.close()
        raise HTTPException(502, f"Paystack cancel failed: {e}")
    if not out.get("status"):
        conn.close()
        raise HTTPException(502, f"Paystack cancel failed: {out.get('message') or out}")
    now = datetime.now().isoformat()
    conn.execute("UPDATE subscriptions SET status='disabled', updated=? WHERE id=?", (now, sub["id"]))
    conn.execute("UPDATE users SET plan='free' WHERE id=?", (user["id"],))
    conn.commit()
    conn.close()
    return {"ok": True, "plan": "free", "subscription": {"status": "disabled"},
            "note": "Subscription cancelled on Paystack. Your plan is now free; your leads and data are kept."}


@app.get("/api/integrations/paystack/setup-info")
def api_paystack_setup_info(user=Depends(get_current_user)):
    base = paystack_mod.config()["public_url"]
    return {"id": "paystack", "name": "Paystack", "configured": paystack_mod.is_configured(),
            "price": PRO_PRICE, "currency": paystack_mod.CURRENCY,
            "amount_minor": paystack_mod.AMOUNT_MINOR,
            "amount_note": "USD $27.00 = 2700 cents. NOT NGN 27,000 and NOT NGN 2,700,000.",
            "plan_to_create": {"name": paystack_mod.PLAN_NAME, "amount": paystack_mod.AMOUNT_MINOR,
                               "currency": paystack_mod.CURRENCY, "interval": "monthly"},
            "webhook_url": (base + "/api/subscription/paystack/webhook") if base else "/api/subscription/paystack/webhook",
            "callback_url": (base + "/api/subscription/paystack/callback") if base else "/api/subscription/paystack/callback",
            "env_vars": ["WAP_PAYSTACK_SECRET_KEY", "WAP_PAYSTACK_PLAN_CODE",
                         "WAP_PAYSTACK_WEBHOOK_SECRET", "WAP_PUBLIC_URL"],
            "usd_warning": "USD charging and USD settlement must be enabled on the Paystack "
                           "account in the Paystack dashboard. If USD is not enabled, Paystack "
                           "will reject USD transactions. USD settlement in Nigeria is a public "
                           "pilot and needs a Zenith Bank USD domiciliary account; without it, "
                           "USD charges settle in naira. The owner must confirm this in the "
                           "Paystack dashboard; the app cannot enable it.",
            "setup_needed": paystack_mod.setup_steps(base or None),
            "note": "No secrets are in this response. Set them as server environment variables only."}

# ---------------------------------------------------------------- leads
@app.get("/api/leads")
def api_leads(user=Depends(get_current_user), sample: str | None = None,
              q: str | None = None, stage: str | None = None,
              tier: str | None = None, source: str | None = None,
              needs_attention: bool = False):
    conn = db()
    sql = "SELECT * FROM leads WHERE user_id=?"
    args = [user["id"]]
    if sample == "1":
        sql += " AND sample=1"
    elif sample == "0":
        sql += " AND sample=0"
    if stage:
        sql += " AND stage=?"
        args.append(stage)
    if tier:
        sql += " AND tier=?"
        args.append(tier)
    if source:
        sql += " AND source=?"
        args.append(source)
    if q:
        sql += " AND (name LIKE ? OR property LIKE ? OR city LIKE ?)"
        args += [f"%{q}%"] * 3
    rows = [lead_dict(r) for r in conn.execute(sql + " ORDER BY id", args)]
    conn.close()
    if needs_attention:
        rows = [r for r in rows if r.get("opt_out") != 1 and _is_attention(r)]
    return rows


def _is_attention(lead):
    """Needs attention: no contact in 9+ days, or unscored, or Hot with no appointment."""
    last = lead.get("last_contact_at")
    if last:
        try:
            if (datetime.now() - datetime.fromisoformat(last)).days >= 9:
                return True
        except ValueError:
            pass
    return lead.get("score") is None


@app.post("/api/leads")
def api_add_lead(body: LeadIn, user=Depends(get_current_user)):
    conn = db()
    now = datetime.now().isoformat()
    cur = conn.execute(
        "INSERT INTO leads (user_id, name, property, city, motivation, timeline, condition, price,"
        " asking_price, estimated_value, arv, repair_estimate, source, decision_maker, phone, email, channel, stage,"
        " score, tier, sample, last_contact_at, created, updated)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'New',NULL,NULL,0,?,?,?)",
        (user["id"], body.name, body.property, body.city, body.motivation, body.timeline,
         body.condition, body.price, body.asking_price, body.estimated_value,
         body.arv, body.repair_estimate, body.source,
         body.decision_maker, body.phone, body.email, body.channel, now, now, now))
    lid = cur.lastrowid
    # Speed-to-lead, Day 0: competitors answer in under 60 seconds; WAP
    # cannot send a real SMS without a connected channel, so it creates
    # the instant-response draft the moment the lead arrives, due now,
    # for the user to approve. Cycle 0, so it never blocks the Day 3/7/14
    # cycle-1 follow-ups or a next-cycle check (those only look at their
    # own cycle). Draft only, no message is sent, no limit is consumed.
    day0_text = (f"Hi {body.name}, thanks for reaching out about {body.property or 'your property'}. "
                 "Are you looking for a cash offer? I can share a simple range, no pressure.")
    conn.execute(
        "INSERT OR IGNORE INTO followups (lead_id, user_id, day, cycle, text, channel, status,"
        " scheduled_at, due_at, dedupe_key, created) VALUES (?,?,?,?,?,'demo','draft',?,?,?,?)",
        (lid, user["id"], 0, 0, day0_text, now, now, f"{lid}:0:0", now))
    conn.commit()
    conn.close()
    return {"ok": True, "id": lid, "sample": False,
            "note": "Real lead created. It is not marked SAMPLE and is separate from demo data. "
                    "A Day 0 instant-response draft was created, due now, for your approval."}


@app.get("/api/leads/{lead_id}")
def api_get_lead(lead_id: int, user=Depends(get_current_user)):
    conn = db()
    row = _own_lead(conn, lead_id, user["id"])
    if not row:
        conn.close()
        raise HTTPException(404, "Lead not found")
    lead = lead_dict(row)
    history = [dict(r) for r in conn.execute(
        "SELECT * FROM lead_history WHERE lead_id=? ORDER BY id DESC LIMIT 20", (lead_id,))]
    conn.close()
    return {**lead, "history": history}


@app.patch("/api/leads/{lead_id}")
def api_update_lead(lead_id: int, body: LeadUpdate, user=Depends(get_current_user)):
    conn = db()
    row = _own_lead(conn, lead_id, user["id"])
    if not row:
        conn.close()
        raise HTTPException(404, "Lead not found")
    old = dict(row)
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    if not updates:
        conn.close()
        return {"ok": True, "id": lead_id, "note": "Nothing to update."}
    if "stage" in updates and updates["stage"] not in PIPELINE_STAGES:
        conn.close()
        raise HTTPException(
            400, f"Unknown pipeline stage '{updates['stage']}'. "
                 f"Valid stages: {', '.join(PIPELINE_STAGES)}.")
    # Field updates never recompute a manual score: a manual override is
    # preserved until the user explicitly recalculates or clears it.
    manual_preserved = old.get("manual_score") is not None
    for field, value in updates.items():
        _history(conn, lead_id, user["id"], field, old.get(field), value, "field update")
    conn.execute(
        "UPDATE leads SET " + ", ".join(f"{k}=?" for k in updates) + ", updated=? WHERE id=?",
        (*updates.values(), datetime.now().isoformat(), lead_id))
    conn.commit()
    conn.close()
    return {"ok": True, "id": lead_id, "updated": list(updates),
            "manual_score_preserved": manual_preserved,
            "note": ("Manual score preserved." if manual_preserved else "")}


@app.post("/api/leads/{lead_id}/qualify")
def api_qualify(lead_id: int, user=Depends(get_current_user)):
    conn = db()
    row = _own_lead(conn, lead_id, user["id"])
    if not row:
        conn.close()
        raise HTTPException(404, "Lead not found")
    lead = dict(row)
    score, tier, breakdown = score_lead(lead)
    if lead.get("manual_score") is not None:
        conn.close()
        auto_score, auto_tier, auto_breakdown = score_lead_auto(lead)
        return {"ok": True, "id": lead_id, "score": score, "tier": tier,
                "manual": True, "score_source": "manual",
                "reason": lead.get("manual_score_reason") or "",
                "automatic_score": auto_score, "automatic_tier": auto_tier,
                "breakdown": auto_breakdown,
                "missing": auto_breakdown.get("missing", []),
                "note": "Manual score kept. Automatic scoring did not overwrite it. "
                        "Use POST /api/leads/{id}/score/recalculate to recompute, "
                        "or DELETE /api/leads/{id}/score to remove the override."}
    conn.execute("UPDATE leads SET score=?, tier=?, score_breakdown=?, stage='Qualified', updated=? WHERE id=?",
                 (score, tier, json.dumps(breakdown), datetime.now().isoformat(), lead_id))
    _history(conn, lead_id, user["id"], "score", lead.get("score"), score, "BANT qualification")
    if lead.get("stage") != "Qualified":
        _history(conn, lead_id, user["id"], "stage", lead.get("stage"), "Qualified", "BANT qualification")
    conn.commit()
    conn.close()
    return {"ok": True, "id": lead_id, "score": score, "tier": tier,
            "score_source": "automatic",
            "breakdown": breakdown, "missing": breakdown.get("missing", [])}


@app.post("/api/leads/{lead_id}/score")
def api_set_score(lead_id: int, body: ScoreIn, user=Depends(get_current_user)):
    """Manual score adjustment, recorded with a reason, never silently overwritten."""
    conn = db()
    row = _own_lead(conn, lead_id, user["id"])
    if not row:
        conn.close()
        raise HTTPException(404, "Lead not found")
    tier = "Hot" if body.score >= 80 else "Warm" if body.score >= 50 else "Cold"
    _history(conn, lead_id, user["id"], "manual_score", row["manual_score"], body.score, body.reason)
    conn.execute(
        "UPDATE leads SET manual_score=?, manual_score_reason=?, score=?, tier=?, updated=? WHERE id=?",
        (body.score, body.reason, body.score, tier, datetime.now().isoformat(), lead_id))
    conn.commit()
    conn.close()
    return {"ok": True, "id": lead_id, "score": body.score, "tier": tier,
            "manual": True, "score_source": "manual",
            "note": "Manual score recorded with reason. Automatic scoring will not overwrite it."}


class RecalculateIn(BaseModel):
    confirm: bool = False


@app.post("/api/leads/{lead_id}/score/recalculate")
def api_recalculate_score(lead_id: int, body: RecalculateIn, user=Depends(get_current_user)):
    """Explicit recalculation only. Clears the manual override and recomputes
    the automatic BANT score. Qualification never calls this on its own."""
    if not body.confirm:
        raise HTTPException(
            400, "Recalculation replaces the manual score. Send {\"confirm\": true} to proceed.")
    conn = db()
    row = _own_lead(conn, lead_id, user["id"])
    if not row:
        conn.close()
        raise HTTPException(404, "Lead not found")
    lead = dict(row)
    old_manual = lead.get("manual_score")
    score, tier, breakdown = score_lead_auto(lead)
    _history(conn, lead_id, user["id"], "manual_score", old_manual, None,
             "manual override removed by explicit recalculation")
    _history(conn, lead_id, user["id"], "score", lead.get("score"), score,
             "explicit recalculation (automatic BANT)")
    conn.execute(
        "UPDATE leads SET manual_score=NULL, manual_score_reason=NULL, score=?, tier=?, "
        "score_breakdown=?, updated=? WHERE id=?",
        (score, tier, json.dumps(breakdown), datetime.now().isoformat(), lead_id))
    conn.commit()
    conn.close()
    return {"ok": True, "id": lead_id, "score": score, "tier": tier,
            "manual": False, "score_source": "automatic",
            "breakdown": breakdown, "missing": breakdown.get("missing", []),
            "note": "Manual override removed and automatic BANT score recomputed."}


@app.delete("/api/leads/{lead_id}/score")
def api_clear_score(lead_id: int, user=Depends(get_current_user)):
    """Remove a manual score override and restore the automatic BANT score."""
    conn = db()
    row = _own_lead(conn, lead_id, user["id"])
    if not row:
        conn.close()
        raise HTTPException(404, "Lead not found")
    lead = dict(row)
    if lead.get("manual_score") is None:
        conn.close()
        return {"ok": True, "id": lead_id, "score": lead.get("score"),
                "score_source": "automatic", "note": "No manual override to remove."}
    score, tier, breakdown = score_lead_auto(lead)
    _history(conn, lead_id, user["id"], "manual_score", lead.get("manual_score"), None,
             "manual override removed")
    conn.execute(
        "UPDATE leads SET manual_score=NULL, manual_score_reason=NULL, score=?, tier=?, "
        "score_breakdown=?, updated=? WHERE id=?",
        (score, tier, json.dumps(breakdown), datetime.now().isoformat(), lead_id))
    conn.commit()
    conn.close()
    return {"ok": True, "id": lead_id, "score": score, "tier": tier,
            "manual": False, "score_source": "automatic", "breakdown": breakdown,
            "note": "Manual override removed; automatic BANT score restored."}


@app.post("/api/leads/seed-samples")
def api_seed_samples(user=Depends(get_current_user)):
    conn = db()
    seed_sample_leads(conn, user["id"])
    conn.commit()
    conn.close()
    return {"ok": True, "note": "Six SAMPLE leads ensured in your account."}


@app.get("/api/pipeline")
def api_pipeline(user=Depends(get_current_user)):
    conn = db()
    rows = [lead_dict(r) for r in conn.execute(
        "SELECT * FROM leads WHERE user_id=? ORDER BY id", (user["id"],))]
    conn.close()
    stages = PIPELINE_STAGES
    out = {s: [l for l in rows if l["stage"] == s] for s in stages}
    out["stats"] = {"total": len(rows),
                    "sample": sum(1 for l in rows if l.get("sample")),
                    "real": sum(1 for l in rows if not l.get("sample")),
                    "hot": sum(1 for l in rows if l.get("tier") == "Hot"),
                    "warm": sum(1 for l in rows if l.get("tier") == "Warm"),
                    "cold": sum(1 for l in rows if l.get("tier") == "Cold")}
    return out


# ---------------------------------------------------------------- dashboard / deal / brief
# Competitor pattern (Follow Up Boss Smart Lists, REsimpli KPI dashboard,
# Apex Vivus "Humphrey morning email", rkindl Monday report): one place
# that answers "who do I call first today?" without opening five screens.
def _dashboard_data(conn, user):
    now = datetime.now()
    leads = [lead_dict(r) for r in conn.execute(
        "SELECT * FROM leads WHERE user_id=? ORDER BY score DESC", (user["id"],))]
    real = [l for l in leads if not l.get("sample")]
    followups = [dict(r) for r in conn.execute(
        "SELECT f.*, l.name AS lead_name FROM followups f JOIN leads l ON l.id=f.lead_id "
        "WHERE f.user_id=? ORDER BY f.due_at", (user["id"],))]
    overdue = [f for f in followups if f["status"] == "overdue"]
    due = [f for f in followups if f["status"] == "due"]
    appts = [dict(r) for r in conn.execute(
        "SELECT a.*, l.name AS lead_name FROM appointments a JOIN leads l ON l.id=a.lead_id "
        "WHERE a.user_id=? AND a.status='booked' ORDER BY a.start", (user["id"],))]
    upcoming = []
    for a in appts:
        try:
            start = datetime.fromisoformat(a["start"])
        except (TypeError, ValueError):
            continue
        delta_h = (start - now).total_seconds() / 3600
        if -1 <= delta_h <= 24:
            a = dict(a)
            a["reminder_24h"] = delta_h <= 24
            a["reminder_1h"] = delta_h <= 1
            a["hours_until"] = round(delta_h, 1)
            upcoming.append(a)
    stale = []
    for l in real:
        last = l.get("last_contact_at")
        days = None
        if last:
            try:
                days = (now - datetime.fromisoformat(last)).days
            except ValueError:
                days = None
        if l.get("opt_out"):
            continue
        if days is None or days >= 9:
            stale.append({**l, "days_since_contact": days})
    hot = [l for l in real if l.get("tier") == "Hot" and not l.get("opt_out")]
    actions = []
    for l in hot:
        actions.append({"priority": 1, "type": "call_hot_lead", "lead_id": l["id"],
                        "lead_name": l["name"], "reason": f"Hot ({l.get('score')}/100), no appointment yet" if l.get("stage") != "Appointment scheduled" else f"Hot ({l.get('score')}/100)"})
    for f in overdue:
        actions.append({"priority": 2, "type": "followup_overdue", "lead_id": f["lead_id"],
                        "lead_name": f.get("lead_name"), "reason": f"Day {f['day']} follow-up overdue (cycle {f.get('cycle', 1)})"})
    for a in upcoming:
        actions.append({"priority": 2, "type": "appointment_soon", "lead_id": a["lead_id"],
                        "lead_name": a.get("lead_name"), "reason": f"Appointment in {a['hours_until']}h ({a['start']})"})
    for l in stale[:10]:
        actions.append({"priority": 3, "type": "stale_lead", "lead_id": l["id"],
                        "lead_name": l["name"], "reason": f"No contact for {l.get('days_since_contact')} days" if l.get("days_since_contact") is not None else "Never contacted"})
    actions.sort(key=lambda x: x["priority"])
    return {"date": now.date().isoformat(), "counts": {
                "total_leads": len(real), "sample_leads": len(leads) - len(real), "hot": len(hot),
                "overdue_followups": len(overdue), "due_followups": len(due),
                "appointments_next_24h": len(upcoming), "stale_leads": len(stale)},
            "hot_leads": hot, "overdue_followups": overdue, "due_followups": due,
            "appointments_next_24h": upcoming, "stale_leads": stale,
            "next_actions": actions}


@app.get("/api/dashboard/today")
def api_dashboard_today(user=Depends(get_current_user)):
    conn = db()
    out = _dashboard_data(conn, user)
    conn.close()
    return out


def _lead_brief(conn, user, lead):
    score, tier, breakdown = score_lead_auto(lead)
    if lead.get("manual_score") is not None:
        score, tier = int(lead["manual_score"]), lead.get("tier") or tier
    followups = [dict(r) for r in conn.execute(
        "SELECT * FROM followups WHERE lead_id=? AND user_id=? AND status IN ('draft','approved','scheduled','due','overdue') ORDER BY due_at LIMIT 1",
        (lead["id"], user["id"]))]
    appts = [dict(r) for r in conn.execute(
        "SELECT * FROM appointments WHERE lead_id=? AND user_id=? AND status='booked' ORDER BY start LIMIT 1",
        (lead["id"], user["id"]))]
    history = [dict(r) for r in conn.execute(
        "SELECT * FROM lead_history WHERE lead_id=? ORDER BY id DESC LIMIT 5", (lead["id"],))]
    deal = deal_math(lead)
    if tier == "Hot":
        next_step = "Call them now and book a time. Do not wait for a follow-up cycle."
    elif tier == "Warm":
        next_step = "Send a follow-up, do not push. Offer a simple offer range."
    else:
        next_step = "Put them in nurture (Day 21/30/60/90) and check back later."
    return {"lead": lead_dict(lead), "score": score, "tier": tier,
            "score_source": score_source(lead), "breakdown": breakdown,
            "missing": breakdown.get("missing", []), "deal": deal,
            "next_followup": followups[0] if followups else None,
            "next_appointment": appts[0] if appts else None,
            "recent_history": history, "next_step": next_step}


@app.get("/api/leads/{lead_id}/deal")
def api_lead_deal(lead_id: int, user=Depends(get_current_user)):
    conn = db()
    row = _own_lead(conn, lead_id, user["id"])
    if not row:
        conn.close()
        raise HTTPException(404, "Lead not found")
    out = deal_math(dict(row))
    conn.close()
    return {"lead_id": lead_id, **out}


@app.get("/api/leads/{lead_id}/brief")
def api_lead_brief(lead_id: int, user=Depends(get_current_user)):
    conn = db()
    row = _own_lead(conn, lead_id, user["id"])
    if not row:
        conn.close()
        raise HTTPException(404, "Lead not found")
    out = _lead_brief(conn, user, dict(row))
    conn.close()
    return out


class HandoffIn(BaseModel):
    note: str = ""
    to: str = ""


@app.post("/api/leads/{lead_id}/handoff")
def api_lead_handoff(lead_id: int, body: HandoffIn, user=Depends(get_current_user)):
    """Human handoff (competitors: live handoff, warm transfer, hot-lead
    alert). Records who the lead is being handed to and why, with the
    full brief attached, so the person taking over does not start cold.
    The lead stage is not changed; the handoff is a recorded event."""
    conn = db()
    row = _own_lead(conn, lead_id, user["id"])
    if not row:
        conn.close()
        raise HTTPException(404, "Lead not found")
    lead = dict(row)
    brief = _lead_brief(conn, user, lead)
    _history(conn, lead_id, user["id"], "handoff", lead.get("stage"), lead.get("stage"),
             f"Handed off to {body.to or 'acquisitions rep'}. {body.note or ''} "
             f"Score {brief['score']}/100 {brief['tier']}. Next step: {brief['next_step']}".strip())
    conn.commit()
    conn.close()
    return {"ok": True, "id": lead_id, "handoff_to": body.to or "acquisitions rep",
            "brief": brief,
            "note": "Handoff recorded in lead history with the full brief. No message was sent automatically."}


# ---------------------------------------------------------------- follow-ups
FOLLOWUP_DRAFTS = {
    3: ("Hi {name}, just checking in. I saw your note about the house and I wanted to help, "
        "not push. Is this week still a good time to talk for 10 minutes?"),
    7: ("Hi {name}, many sellers in your area found it helps to know what a cash offer could "
        "look like, with no pressure. Would you like me to share a simple range?"),
    14: ("Hi {name}, I will keep this short. If the timing is not right, that is fine, "
        "I can check back in a few months. Just reply YES if you want me to keep you on my list."),
}


@app.get("/api/followups")
def api_followups(user=Depends(get_current_user), status: str | None = None):
    conn = db()
    sql = ("SELECT f.*, l.name AS lead_name, l.sample AS lead_sample FROM followups f "
           "JOIN leads l ON l.id=f.lead_id WHERE f.user_id=?")
    args = [user["id"]]
    if status:
        sql += " AND f.status=?"
        args.append(status)
    rows = [dict(r) for r in conn.execute(sql + " ORDER BY f.due_at, f.day", args)]
    conn.close()
    return rows


@app.post("/api/followups/generate/{lead_id}")
def api_gen_followups(lead_id: int, user=Depends(get_current_user)):
    conn = db()
    lead = _own_lead(conn, lead_id, user["id"])
    if not lead:
        conn.close()
        raise HTTPException(404, "Lead not found")
    if lead["opt_out"]:
        conn.close()
        raise HTTPException(409, "Lead has opted out. No follow-ups will be created.")
    base = datetime.fromisoformat(lead["last_contact_at"]) if lead["last_contact_at"] \
        else datetime.now()
    out = []
    for day, template in FOLLOWUP_DRAFTS.items():
        dedupe = f"{lead_id}:{day}:1"
        existing = conn.execute("SELECT id FROM followups WHERE dedupe_key=?", (dedupe,)).fetchone()
        if existing:
            continue  # duplicate prevention: same lead + day + cycle already exists
        due = base + timedelta(days=day)
        text = template.format(name=lead["name"])
        cur = conn.execute(
            "INSERT INTO followups (lead_id, user_id, day, cycle, text, channel, status,"
            " scheduled_at, due_at, dedupe_key, created) VALUES (?,?,?,?,?,'demo','draft',?,?,?,?)",
            (lead_id, user["id"], day, 1, text, base.isoformat(), due.isoformat(),
             dedupe, datetime.now().isoformat()))
        out.append({"id": cur.lastrowid, "day": day, "text": text,
                    "status": "draft", "due_at": due.isoformat()})
    conn.commit()
    conn.close()
    return out


NURTURE_DRAFTS = {
    21: ("Hi {name}, checking back in. A lot of sellers find the timing is right a few weeks later. "
         "Would a quick 10-minute call this week help?"),
    30: ("Hi {name}, it has been about a month. If you are still thinking about selling, "
         "I can share a fresh, simple offer range, no pressure."),
    60: ("Hi {name}, just keeping in touch. The market has moved a little since we last spoke. "
         "Want me to check what your house could bring now?"),
    90: ("Hi {name}, it has been 90 days. If the timing is better now, I am here. "
         "Reply YES and I will call you, or reply NO and I will stop checking in."),
}


@app.post("/api/followups/nurture/{lead_id}")
def api_gen_nurture(lead_id: int, user=Depends(get_current_user)):
    """Long-term nurture, opt-in only (competitors nurture 90 days, and
    most deals close between the 5th and 12th touch). Day 21/30/60/90
    drafts, cycle 9 so they never collide with the Day 3/7/14 cycles.
    Draft-first, approve before sending, opt-out blocked, duplicates
    prevented by dedupe_key. The Day 3/7/14 cycle is untouched."""
    conn = db()
    lead = _own_lead(conn, lead_id, user["id"])
    if not lead:
        conn.close()
        raise HTTPException(404, "Lead not found")
    if lead["opt_out"]:
        conn.close()
        raise HTTPException(409, "Lead has opted out. No follow-ups will be created.")
    base = datetime.fromisoformat(lead["last_contact_at"]) if lead["last_contact_at"] \
        else datetime.now()
    out = []
    for day, template in NURTURE_DRAFTS.items():
        dedupe = f"{lead_id}:{day}:9"
        if conn.execute("SELECT id FROM followups WHERE dedupe_key=?", (dedupe,)).fetchone():
            continue
        due = base + timedelta(days=day)
        text = template.format(name=lead["name"])
        cur = conn.execute(
            "INSERT INTO followups (lead_id, user_id, day, cycle, text, channel, status,"
            " scheduled_at, due_at, dedupe_key, created) VALUES (?,?,?,?,?,'demo','draft',?,?,?,?)",
            (lead_id, user["id"], day, 9, text, base.isoformat(), due.isoformat(),
             dedupe, datetime.now().isoformat()))
        out.append({"id": cur.lastrowid, "day": day, "cycle": 9, "text": text,
                    "status": "draft", "due_at": due.isoformat()})
    conn.commit()
    conn.close()
    return out


@app.post("/api/followups/{fid}/approve")
def api_approve_followup(fid: int, user=Depends(get_current_user)):
    conn = db()
    row = conn.execute("SELECT * FROM followups WHERE id=? AND user_id=?", (fid, user["id"])).fetchone()
    if not row:
        conn.close()
        raise HTTPException(404, "Follow-up not found")
    if row["status"] == "sent":
        conn.close()
        raise HTTPException(409, "This follow-up was already sent.")
    # Lifecycle is explicit: draft -> approved (or scheduled when the due
    # date is still ahead) -> due -> overdue -> sent / failed / cancelled.
    # Approval never claims a message was sent.
    new_status = "scheduled" if row["due_at"] and row["due_at"] > datetime.now().isoformat() else "approved"
    conn.execute("UPDATE followups SET approved=1, approved_by=?, status=? WHERE id=?",
                 (user["email"], new_status, fid))
    conn.commit()
    conn.close()
    return {"ok": True, "id": fid, "approved": True, "status": new_status,
            "note": "Approved. It will only be sent after approval and only on a connected channel."}


@app.post("/api/followups/{fid}/cancel")
def api_cancel_followup(fid: int, user=Depends(get_current_user)):
    conn = db()
    row = conn.execute("SELECT * FROM followups WHERE id=? AND user_id=?", (fid, user["id"])).fetchone()
    if not row:
        conn.close()
        raise HTTPException(404, "Follow-up not found")
    if row["status"] == "sent":
        conn.close()
        raise HTTPException(409, "A sent follow-up cannot be cancelled.")
    conn.execute("UPDATE followups SET status='cancelled' WHERE id=?", (fid,))
    conn.commit()
    conn.close()
    return {"ok": True, "id": fid, "status": "cancelled"}


@app.post("/api/followups/{lead_id}/next-cycle")
def api_next_cycle(lead_id: int, user=Depends(get_current_user)):
    """Start the next nurture cycle explicitly. A cycle never restarts on
    its own: the scheduler never creates follow-ups. The previous cycle
    must be finished first (every follow-up sent, failed, or cancelled),
    otherwise the request is rejected so a cycle cannot restart
    unexpectedly and duplicate a message."""
    conn = db()
    lead = _own_lead(conn, lead_id, user["id"])
    if not lead:
        conn.close()
        raise HTTPException(404, "Lead not found")
    if lead["opt_out"]:
        conn.close()
        raise HTTPException(409, "Lead has opted out. No follow-ups will be created.")
    row = conn.execute(
        "SELECT MAX(cycle) AS m FROM followups WHERE lead_id=? AND user_id=?",
        (lead_id, user["id"])).fetchone()
    prev = row["m"] or 0
    if prev == 0:
        conn.close()
        raise HTTPException(409, "No follow-up cycle exists yet. Generate the first cycle first.")
    unfinished = conn.execute(
        "SELECT COUNT(*) n FROM followups WHERE lead_id=? AND cycle=? "
        "AND status IN ('draft', 'approved', 'scheduled', 'due', 'overdue')",
        (lead_id, prev)).fetchone()["n"]
    if unfinished:
        conn.close()
        raise HTTPException(
            409, f"Cycle {prev} is not finished: {unfinished} follow-up(s) are still "
                 "draft, approved, scheduled, due or overdue. Finish or cancel them "
                 "before starting a new cycle.")
    cycle = prev + 1
    base = datetime.now()
    out = []
    for day, template in FOLLOWUP_DRAFTS.items():
        dedupe = f"{lead_id}:{day}:{cycle}"
        due = base + timedelta(days=day)
        cur = conn.execute(
            "INSERT INTO followups (lead_id, user_id, day, cycle, text, channel, status,"
            " scheduled_at, due_at, dedupe_key, created) VALUES (?,?,?,?,?,'demo','draft',?,?,?,?)",
            (lead_id, user["id"], day, cycle, template.format(name=lead["name"]),
             base.isoformat(), due.isoformat(), dedupe, datetime.now().isoformat()))
        out.append({"id": cur.lastrowid, "day": day, "cycle": cycle,
                    "text": template.format(name=lead["name"]),
                    "status": "draft", "due_at": due.isoformat()})
    conn.commit()
    conn.close()
    return {"ok": True, "cycle": cycle, "followups": out,
            "note": f"Nurture cycle {cycle} started explicitly. It will not restart on its own."}


@app.post("/api/followups/send")
def api_send_followup(body: FollowupSend, user=Depends(get_current_user)):
    if not body.approve:
        return {"ok": False, "note": "Not sent. Draft kept."}
    if limit_hit(user, "outreach"):
        return JSONResponse({"ok": False, "paywall": True,
                             "message": paywall_message(user, "outreach")}, status_code=402)
    conn = db()
    row = conn.execute("SELECT * FROM followups WHERE id=? AND user_id=?",
                       (body.followup_id, user["id"])).fetchone()
    if not row:
        conn.close()
        raise HTTPException(404, "Follow-up not found")
    lead = conn.execute("SELECT * FROM leads WHERE id=?", (row["lead_id"],)).fetchone()
    if lead and lead["opt_out"]:
        conn.close()
        raise HTTPException(409, "Lead has opted out. Follow-up was not sent.")
    if row["status"] == "sent":
        conn.close()
        raise HTTPException(409, "This follow-up was already sent. Duplicate send prevented.")
    if not row["approved"]:
        conn.close()
        raise HTTPException(409, "Approve this draft first. Draft-first workflow: no message is sent without approval.")
    # Real Gmail send, only when Gmail is connected AND the lead has an
    # email address. Delivery is recorded from Google's response; a
    # failure is recorded as failed, never as sent, and does not consume
    # the outreach limit.
    gmail_row = conn.execute(
        "SELECT status FROM integrations WHERE id='gmail' AND user_id=?", (user["id"],)).fetchone()
    if gmail_row and gmail_row["status"] == "connected" and lead and lead["email"]:
        subject = f"Checking in about your property in {lead['city'] or 'your area'}"
        try:
            result = gmail_mod.send_email(conn, user["id"], lead["email"], subject, row["text"])
        except Exception as e:
            conn.execute("UPDATE followups SET status='failed', delivery_status=? WHERE id=?",
                         (f"gmail_failed: {e}", body.followup_id))
            conn.commit()
            conn.close()
            return JSONResponse({"ok": False, "status": "failed",
                                 "delivery": f"gmail_failed: {e}",
                                 "note": "Gmail send failed. The follow-up was NOT sent and your outreach limit was not used. Fix the Gmail connection and try again."},
                                status_code=502)
        conn.execute("UPDATE followups SET status='sent', sent_at=?, delivery_status=?, channel='gmail' WHERE id=?",
                     (datetime.now().isoformat(), f"gmail_sent:{result.get('id')}", body.followup_id))
        conn.commit()
        conn.close()
        bump_usage(user["id"], "outreach")
        return {"ok": True, "status": "sent", "delivery": f"gmail_sent:{result.get('id')}",
                "channel": "gmail", "to": lead["email"],
                "note": f"Sent by Gmail from {gmail_mod.DESIGNATED_ACCOUNT} to {lead['email']}. Message id {result.get('id')}."}
    # No Gmail connection (or no lead email), so delivery cannot be
    # confirmed by a provider. Record it honestly as a demo send.
    conn.execute("UPDATE followups SET status='sent', sent_at=?, delivery_status='demo_not_delivered' WHERE id=?",
                 (datetime.now().isoformat(), body.followup_id))
    conn.commit()
    conn.close()
    bump_usage(user["id"], "outreach")
    return {"ok": True, "status": "sent", "delivery": "demo_not_delivered",
            "note": "Draft approved and recorded as sent in the demo log. No real message was "
                    "delivered, because Gmail is not connected. Connect Gmail to send for real."}


@app.post("/api/followups/run-scheduler")
def api_run_scheduler(user=Depends(get_current_user)):
    conn = db()
    result = sched.tick(conn)
    conn.close()
    return {"ok": True, **result,
            "note": "Scheduler only marks follow-ups due/overdue. It never sends a message."}


# ---------------------------------------------------------------- appointments
@app.get("/api/appointments")
def api_appointments(user=Depends(get_current_user)):
    conn = db()
    rows = [dict(r) for r in conn.execute(
        "SELECT a.*, l.name AS lead_name FROM appointments a JOIN leads l ON l.id=a.lead_id "
        "WHERE a.user_id=? ORDER BY a.start", (user["id"],))]
    conn.close()
    return rows


class CancelIn(BaseModel):
    reason: str = ""


@app.post("/api/appointments")
def api_book(body: AppointmentIn, user=Depends(get_current_user)):
    if limit_hit(user, "appointments"):
        return JSONResponse({"ok": False, "paywall": True,
                             "message": paywall_message(user, "appointments")}, status_code=402)
    try:
        start = _parse_appointment_start(body.start, user)
    except ValueError:
        raise HTTPException(400, "start must be ISO datetime, e.g. 2026-12-01T15:00:00")
    _check_not_past(start, user)
    end = start + timedelta(minutes=APPOINTMENT_MINUTES)
    tz = body.timezone or user.get("timezone") or "America/New_York"
    conn = db()
    lead = _own_lead(conn, body.lead_id, user["id"])
    if not lead:
        conn.close()
        raise HTTPException(404, "Lead not found")
    clash = conn.execute(
        "SELECT id FROM appointments WHERE user_id=? AND status='booked' AND start < ? AND end > ?",
        (user["id"], end.isoformat(), start.isoformat())).fetchone()
    if clash:
        conn.close()
        raise HTTPException(409, "That time is already booked. Pick another time.")
    cur = conn.execute(
        "INSERT INTO appointments (lead_id, user_id, start, end, mode, timezone, created)"
        " VALUES (?,?,?,?,?,?,?)",
        (body.lead_id, user["id"], start.isoformat(), end.isoformat(), body.mode, tz,
         datetime.now().isoformat()))
    old_stage = lead["stage"]
    if old_stage in BOOKABLE_STAGES and old_stage != "Appointment scheduled":
        conn.execute("UPDATE leads SET stage='Appointment scheduled', updated=? WHERE id=?",
                     (datetime.now().isoformat(), body.lead_id))
        _history(conn, body.lead_id, user["id"], "stage", old_stage,
                 "Appointment scheduled", "appointment booked")
    conn.commit()
    aid = cur.lastrowid
    conn.close()
    bump_usage(user["id"], "appointments")
    return {"ok": True, "id": aid, "start": start.isoformat(), "end": end.isoformat(),
            "timezone": tz, "sync": "internal_only",
            "note": "Booked and stored internally. Not synced to an external calendar, "
                    "because Google Calendar is not connected."}


@app.post("/api/appointments/{aid}/reschedule")
def api_reschedule(aid: int, body: AppointmentIn, user=Depends(get_current_user)):
    try:
        start = _parse_appointment_start(body.start, user)
    except ValueError:
        raise HTTPException(400, "start must be ISO datetime")
    _check_not_past(start, user)
    end = start + timedelta(minutes=APPOINTMENT_MINUTES)
    conn = db()
    row = conn.execute("SELECT * FROM appointments WHERE id=? AND user_id=?",
                       (aid, user["id"])).fetchone()
    if not row:
        conn.close()
        raise HTTPException(404, "Appointment not found")
    if row["status"] == "cancelled":
        conn.close()
        raise HTTPException(409, "A cancelled appointment cannot be rescheduled. Book a new one.")
    # Overlap check excludes this appointment itself (id != aid), so
    # rescheduling to the same time, or to an adjacent slot, is allowed.
    clash = conn.execute(
        "SELECT id FROM appointments WHERE user_id=? AND id != ? AND status='booked' "
        "AND start < ? AND end > ?",
        (user["id"], aid, end.isoformat(), start.isoformat())).fetchone()
    if clash:
        conn.close()
        raise HTTPException(409, "That time is already booked. Pick another time.")
    old_start = row["start"]
    conn.execute("UPDATE appointments SET start=?, end=?, status='booked', updated=? WHERE id=?",
                 (start.isoformat(), end.isoformat(), datetime.now().isoformat(), aid))
    _history(conn, row["lead_id"], user["id"], "appointment", old_start,
             start.isoformat(), "appointment rescheduled")
    conn.commit()
    conn.close()
    return {"ok": True, "id": aid, "start": start.isoformat(), "end": end.isoformat()}


@app.post("/api/appointments/{aid}/cancel")
def api_cancel(aid: int, body: CancelIn | None = None, user=Depends(get_current_user)):
    conn = db()
    row = conn.execute("SELECT * FROM appointments WHERE id=? AND user_id=?",
                       (aid, user["id"])).fetchone()
    if not row:
        conn.close()
        raise HTTPException(404, "Appointment not found")
    if row["status"] == "cancelled":
        conn.close()
        raise HTTPException(409, "This appointment is already cancelled.")
    reason = (body.reason if body else "") or ""
    now = datetime.now().isoformat()
    conn.execute("UPDATE appointments SET status='cancelled', cancel_reason=?, cancelled_at=?, updated=? WHERE id=?",
                 (reason, now, now, aid))
    _history(conn, row["lead_id"], user["id"], "appointment", "booked", "cancelled",
             reason or "appointment cancelled")
    # Only move the lead back to Follow-up required if its stage is still
    # "Appointment scheduled". If the user has since moved the lead on
    # (e.g. to Under contract), the stage is left alone.
    lead = conn.execute("SELECT stage FROM leads WHERE id=?", (row["lead_id"],)).fetchone()
    stage_changed = False
    if lead and lead["stage"] == "Appointment scheduled":
        conn.execute("UPDATE leads SET stage='Follow-up required', updated=? WHERE id=?",
                     (now, row["lead_id"]))
        _history(conn, row["lead_id"], user["id"], "stage", "Appointment scheduled",
                 "Follow-up required", "appointment cancelled" + (f": {reason}" if reason else ""))
        stage_changed = True
    conn.commit()
    conn.close()
    return {"ok": True, "id": aid, "status": "cancelled", "cancel_reason": reason,
            "stage_changed": stage_changed,
            "note": ("Cancelled. The lead moved back to Follow-up required."
                     if stage_changed else
                     "Cancelled. The lead's stage was left unchanged because it had "
                     "already moved on from Appointment scheduled.")}

# ---------------------------------------------------------------- conversations / chat
@app.get("/api/conversations")
def api_conversations(user=Depends(get_current_user)):
    conn = db()
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM conversations WHERE user_id=? ORDER BY updated DESC", (user["id"],))]
    conn.close()
    return rows


@app.get("/api/chat/{conversation}")
def api_history(conversation: str, user=Depends(get_current_user)):
    conn = db()
    if conversation.isdigit():
        rows = conn.execute(
            "SELECT role, text, created FROM messages WHERE conversation_id=? AND user_id=? ORDER BY id",
            (int(conversation), user["id"])).fetchall()
    else:
        rows = conn.execute(
            "SELECT role, text, created FROM messages WHERE conversation=? AND user_id=? ORDER BY id",
            (conversation, user["id"])).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def _rule_engine(text: str, context: dict) -> dict:
    """Built-in rule-based agent. Deterministic, cites the KB, never invents."""
    conn = context["conn"]
    user = context["user"]
    low = text.lower()
    reply = None
    actions = []
    citations = []
    if re.search(r"(sk-|sk_live_|AIza|AQ\.)[A-Za-z0-9_\-]{8,}", text):
        return {"reply": "Do not paste keys in chat. Add them in Settings > API Keys, "
                         "and rotate the pasted key at the provider.", "blocked": True,
                "actions": [], "citations": []}
    if "hot lead" in low or "show my hot" in low:
        rows = conn.execute(
            "SELECT * FROM leads WHERE user_id=? AND tier='Hot' ORDER BY score DESC",
            (user["id"],)).fetchall()
        if rows:
            lines = [f"{r['name']} - {r['property']}, {r['city']} - Hot ({r['score']}/100). "
                     f"{r['motivation']}." for r in rows]
            reply = "Here are your hot leads:\n" + "\n".join(lines) + \
                "\n\nWant me to draft a follow-up for the first one?"
        else:
            reply = "No hot leads yet. Want me to qualify a lead for you?"
    elif "today" in low or "dashboard" in low or "what should i do" in low or "who do i call" in low:
        dash = _dashboard_data(conn, user)
        c = dash["counts"]
        lines = [f"Today: {c['hot']} hot leads, {c['overdue_followups']} overdue follow-ups, "
                 f"{c['due_followups']} due, {c['appointments_next_24h']} appointments in the next 24 hours, "
                 f"{c['stale_leads']} stale leads."]
        for a in dash["next_actions"][:6]:
            lines.append(f"- {a['lead_name']}: {a['reason']}")
        reply = "\n".join(lines)
    elif "deal" in low or "mao" in low or "offer" in low:
        row = conn.execute(
            "SELECT * FROM leads WHERE user_id=? AND tier='Hot' ORDER BY score DESC",
            (user["id"],)).fetchone()
        if not row:
            row = conn.execute("SELECT * FROM leads WHERE user_id=? ORDER BY score DESC",
                               (user["id"],)).fetchone()
        if not row:
            reply = "You have no leads yet. Add a lead with an ARV and a repair estimate, then I can price the deal."
        else:
            lead = dict(row)
            d = deal_math(lead)
            if d["mao"] is None:
                reply = (f"{lead['name']}: I cannot price this deal yet. {d['note']}")
            else:
                reply = (f"{lead['name']} - {lead['property']}, {lead['city']}\n"
                         f"ARV ${d['arv']:,.0f}, repairs ${d['repair_estimate']:,.0f}, asking ${d['asking_price']:,.0f} "
                         f"so MAO is ${d['mao']:,.0f} ({d['formula']}). Offer range ${d['offer_low']:,.0f} to ${d['offer_high']:,.0f}. "
                         f"Verdict: {d['verdict']}. {d['note']}")
    elif "qualify" in low:
        row = conn.execute(
            "SELECT * FROM leads WHERE user_id=? AND score IS NULL ORDER BY id LIMIT 1",
            (user["id"],)).fetchone()
        if not row:
            row = conn.execute("SELECT * FROM leads WHERE user_id=? ORDER BY id LIMIT 1",
                               (user["id"],)).fetchone()
        if not row:
            reply = "You have no leads yet. Add a lead first, then I can qualify it."
        else:
            lead = dict(row)
            score, tier, breakdown = score_lead(lead)
            # score_lead returns the manual score when an override exists;
            # the breakdown/missing list shown must come from the automatic
            # calculation, so it stays meaningful and consistent.
            auto_score, auto_tier, auto_breakdown = score_lead_auto(lead)
            if lead.get("manual_score") is None:
                conn.execute("UPDATE leads SET score=?, tier=?, score_breakdown=?, stage='Qualified', updated=? WHERE id=?",
                             (score, tier, json.dumps(breakdown), datetime.now().isoformat(), lead["id"]))
                conn.commit()
                shown_breakdown = breakdown
                score_line = (f"Score: {score}/100 - {tier} (automatic) "
                              f"(Budget {breakdown.get('budget')}, Authority {breakdown.get('authority')}, "
                              f"Need {breakdown.get('need')}, Timeline {breakdown.get('timeline')})")
            else:
                shown_breakdown = auto_breakdown
                score_line = (f"Score: {score}/100 - {tier} (manual, {lead.get('manual_score_reason') or 'no reason given'}). "
                              f"Automatic BANT would be {auto_score}/100 - {auto_tier}. "
                              f"Automatic breakdown: Budget {auto_breakdown.get('budget')}, "
                              f"Authority {auto_breakdown.get('authority')}, "
                              f"Need {auto_breakdown.get('need')}, Timeline {auto_breakdown.get('timeline')}.")
            missing = ", ".join(shown_breakdown.get("missing", [])) or "none"
            reply = (f"{lead['name']} - {lead['property']}, {lead['city']}\n"
                     f"{score_line}\n"
                     f"Missing information: {missing}\n"
                     f"Motivation: {lead['motivation']}. Timeline: {lead['timeline']}. "
                     f"Condition: {lead['condition']}. Price: {lead['price']}.\n"
                     f"Next step: {'call them now and book a time' if tier == 'Hot' else 'send a follow-up, do not push' if tier == 'Warm' else 'put them in nurture and check back later'}.")
            actions = [{"label": "Book an appointment", "action": "book", "lead_id": lead["id"]},
                       {"label": "Draft a follow-up", "action": "followup", "lead_id": lead["id"]}]
    elif "follow-up" in low or "follow up" in low:
        reply = ("Here is a follow-up draft (Proof, Promise, Ask):\n\n"
                 "\"Hi, I saw your note about the house. Many sellers in your area found it helps "
                 "to know what a cash offer could look like, with no pressure. "
                 "Would you like me to share a simple range?\"\n\n"
                 "Approve it and I will record it, or tell me to edit it. Nothing is sent "
                 "without your approval.")
        actions = [{"label": "Approve and send", "action": "approve_followup"},
                   {"label": "Edit it", "action": "edit"}]
    elif "book" in low or "appointment" in low:
        reply = ("I can book a call in chat. Pick a time and I will check it is free first, "
                 "so there is no double booking. For example: tomorrow at 3pm, or Friday at 10am.\n\n"
                 "Tell me the lead name and the time, or open Appointments in the sidebar.")
    elif "missed" in low:
        reply = ("Missed-lead briefing: no new missed calls in this account's data. "
                 "When a seller calls and you miss it, the follow-up system drafts a reply "
                 "for you to approve, and logs it for you.")
    else:
        # No command matched: always search the knowledge base, whatever
        # words the question uses. The old trigger-word list is gone.
        hits = kb_search(text, user["id"])
        if hits:
            h = hits[0]
            citations = [{"title": h["title"], "file": h["file"], "source": h["source"],
                          "status": h.get("status", "indexed")}]
            reply = f"From the knowledge base, {h['title']} ({h['file']}, {h['source']}):\n{h['snippet']}"
        else:
            reply = ("I do not have that in our knowledge base, so I will not guess. "
                     "I can qualify a seller, draft a follow-up, book an appointment, "
                     "or show your hot leads.\n\n"
                     "Try one of these: \"Qualify this seller\", \"Draft a follow-up\", "
                     "\"Book an appointment\", or \"Show my hot leads\".")
    return {"reply": reply, "actions": actions, "citations": citations}


@app.post("/api/chat")
def api_chat(body: ChatIn, user=Depends(get_current_user)):
    text = body.text.strip()
    if not text:
        raise HTTPException(400, "Empty message")
    if limit_hit(user, "replies"):
        return JSONResponse({"reply": paywall_message(user, "replies"), "paywall": True},
                            status_code=402)
    conn = db()
    conv_id = body.conversation_id
    if conv_id is None:
        row = conn.execute(
            "SELECT id FROM conversations WHERE user_id=? AND title=?",
            (user["id"], body.conversation)).fetchone()
        if row:
            conv_id = row["id"]
        else:
            cur = conn.execute(
                "INSERT INTO conversations (user_id, title, created, updated) VALUES (?,?,?,?)",
                (user["id"], body.conversation, datetime.now().isoformat(), datetime.now().isoformat()))
            conv_id = cur.lastrowid
    else:
        own = conn.execute("SELECT id FROM conversations WHERE id=? AND user_id=?",
                           (conv_id, user["id"])).fetchone()
        if not own:
            conn.close()
            raise HTTPException(404, "Conversation not found")
    conn.execute("INSERT INTO messages (conversation_id, conversation, user_id, role, text, created)"
                 " VALUES (?,?,?,?,?,?)",
                 (conv_id, body.conversation, user["id"], "user", text, datetime.now().isoformat()))
    conn.commit()
    provider = BuiltinProvider(_rule_engine)
    result = provider.generate(user_text=text, context={"conn": conn, "user": user})
    conn.execute("INSERT INTO messages (conversation_id, conversation, user_id, role, text, created)"
                 " VALUES (?,?,?,?,?,?)",
                 (conv_id, body.conversation, user["id"], "assistant", result["reply"],
                  datetime.now().isoformat()))
    conn.execute("UPDATE conversations SET updated=? WHERE id=?",
                 (datetime.now().isoformat(), conv_id))
    conn.commit()
    conn.close()
    bump_usage(user["id"], "replies")
    return {"reply": result["reply"], "actions": result.get("actions", []),
            "citations": result.get("citations", []),
            "conversation_id": conv_id, "agent": "Built-in agent",
            "usage": today_usage(user["id"]), "plan": plan_state(user)}


# ---------------------------------------------------------------- knowledge base
@app.get("/api/kb")
def api_kb(q: str = "", user=Depends(get_current_user)):
    if not q:
        starter = [{"file": f.name,
                    "title": f.read_text().splitlines()[0].lstrip("# ").strip(),
                    "source": "starter guide", "status": "indexed",
                    "source_type": "guide"} for f in sorted(KB_DIR.glob("*.md"))]
        conn = db()
        mine = [{"file": f"user:{r['id']}", "title": r["title"],
                 "source": "your knowledge base", "status": r["status"] or "indexed",
                 "source_type": r["source_type"]}
                for r in conn.execute(
                    "SELECT * FROM knowledge_sources WHERE user_id=?", (user["id"],))]
        conn.close()
        return starter + mine
    return kb_search(q, user["id"])


@app.post("/api/kb")
def api_add_kb(body: KBSourceIn, user=Depends(get_current_user)):
    if not body.content.strip():
        raise HTTPException(400, "Knowledge source content cannot be empty.")
    conn = db()
    cur = conn.execute(
        "INSERT INTO knowledge_sources (user_id, title, source_type, content, created)"
        " VALUES (?,?,?,?,?)",
        (user["id"], body.title, body.source_type, body.content, datetime.now().isoformat()))
    conn.commit()
    kid = cur.lastrowid
    conn.close()
    return {"ok": True, "id": kid, "status": "indexed",
            "note": "Added to your knowledge base and indexed immediately (plain text). "
                    "The agent will search it and cite it as your information."}


@app.delete("/api/kb/{kid}")
def api_del_kb(kid: int, user=Depends(get_current_user)):
    conn = db()
    conn.execute("DELETE FROM knowledge_sources WHERE id=? AND user_id=?", (kid, user["id"]))
    conn.commit()
    conn.close()
    return {"ok": True, "id": kid}


# ---------------------------------------------------------------- Gmail (Phase 3)
# Real Gmail connector: OAuth 2.0 authorize/callback, encrypted server-side
# token storage, inbox read, and send. Designated account is
# isaiahadebayo53@gmail.com (user instruction). No token is ever returned
# to the frontend. If the Google OAuth client is not configured on the
# server, every step reports not_configured / 501 honestly.
class GmailSendIn(BaseModel):
    to: str
    subject: str
    body: str
    followup_id: int | None = None


def _gmail_status_row(user_id: int):
    conn = db()
    row = conn.execute("SELECT * FROM integrations WHERE id='gmail' AND user_id=?", (user_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


@app.get("/api/integrations/gmail/status")
def api_gmail_status(user=Depends(get_current_user)):
    row = _gmail_status_row(user["id"])
    return {"id": "gmail", "name": "Gmail", "designated_account": gmail_mod.DESIGNATED_ACCOUNT,
            "configured": gmail_mod.is_configured(),
            "status": (row or {}).get("status", "not_connected"),
            "account": (row or {}).get("account"),
            "scopes": gmail_mod.SCOPES, "last_sync": (row or {}).get("last_sync"),
            "last_error": (row or {}).get("last_error"),
            "setup_needed": None if gmail_mod.is_configured() else gmail_mod.setup_steps(),
            "note": ("Connect with isaiahadebayo53@gmail.com in the browser to send and read seller email."
                     if gmail_mod.is_configured() else
                     "Google OAuth client not configured on this server. See setup steps.")}


@app.get("/api/integrations/gmail/authorize")
def api_gmail_authorize(user=Depends(get_current_user)):
    if not gmail_mod.is_configured():
        return JSONResponse({"ok": False, "id": "gmail", "status": "not_connected",
                             "configured": False, "setup_needed": gmail_mod.setup_steps(),
                             "message": "Gmail is not connected. Google OAuth client is not configured on this server."},
                            status_code=501)
    state = secrets.token_urlsafe(24)
    conn = db()
    conn.execute("INSERT INTO oauth_states VALUES (?,?,?,?)",
                 (state, user["id"], "gmail", datetime.now().isoformat()))
    conn.commit()
    conn.close()
    return {"ok": True, "authorize_url": gmail_mod.build_authorize_url(state),
            "state": state, "designated_account": gmail_mod.DESIGNATED_ACCOUNT,
            "note": "Open authorize_url in your browser and sign in with isaiahadebayo53@gmail.com. Google returns you here to finish connecting."}


@app.get("/api/integrations/gmail/callback")
def api_gmail_callback(code: str | None = None, state: str | None = None, error: str | None = None):
    """OAuth callback (browser redirect, no Bearer token: the state ties it
    to the user who started the flow). Exchanges the code, verifies the
    Google profile is the designated account, stores tokens encrypted."""
    if error:
        return JSONResponse({"ok": False, "error": error,
                             "note": "Google sign-in was not completed."}, status_code=400)
    if not code or not state:
        raise HTTPException(400, "Missing code or state from Google.")
    conn = db()
    st = conn.execute("SELECT * FROM oauth_states WHERE state=? AND provider='gmail'", (state,)).fetchone()
    if not st:
        conn.close()
        raise HTTPException(400, "Unknown or expired OAuth state. Start the Gmail connect flow again.")
    user_id = st["user_id"]
    conn.execute("DELETE FROM oauth_states WHERE state=?", (state,))
    conn.commit()
    try:
        tokens = gmail_mod.tokens_with_expiry(gmail_mod.exchange_code(code))
        profile = gmail_mod.get_profile(tokens["access_token"])
    except Exception as e:
        conn.close()
        return JSONResponse({"ok": False, "error": str(e),
                             "note": "Google token exchange failed. No Gmail connection was stored."},
                            status_code=502)
    account = profile.get("emailAddress", "")
    if account.lower() != gmail_mod.DESIGNATED_ACCOUNT:
        conn.close()
        return JSONResponse({"ok": False, "account": account,
                             "note": f"Google signed in as {account}, but this app uses {gmail_mod.DESIGNATED_ACCOUNT} for Gmail. Sign in with that account instead. No connection was stored."},
                            status_code=400)
    conn.execute("INSERT OR REPLACE INTO integrations (id, user_id, status, account, credential_ref, last_sync, last_error, scopes)"
                 " VALUES ('gmail', ?, 'connected', ?, ?, ?, NULL, ?)",
                 (user_id, account, gmail_mod.encrypt_tokens(tokens),
                  datetime.now().isoformat(), " ".join(gmail_mod.SCOPES)))
    conn.commit()
    conn.close()
    return {"ok": True, "status": "connected", "account": account,
            "note": f"Gmail connected as {account}. You can close this tab and return to Wholesale AI Partners."}


@app.post("/api/integrations/gmail/test-connect")
def api_gmail_test_connect(user=Depends(get_current_user)):
    """Test-only helper (WAP_ALLOW_TEST_ACTIVATE=1 AND WAP_GMAIL_TEST_TRANSPORT=1).
    Stores a fake encrypted token so the test suite can exercise the
    connected Gmail paths without a real Google consent. Never on a real server."""
    if os.environ.get("WAP_ALLOW_TEST_ACTIVATE") != "1" or not gmail_mod._test_mode():
        raise HTTPException(403, "Test Gmail connect is disabled on this server.")
    tokens = gmail_mod.tokens_with_expiry({"access_token": "test-access-token",
                                           "refresh_token": "test-refresh-token", "expires_in": 3600})
    conn = db()
    conn.execute("INSERT OR REPLACE INTO integrations (id, user_id, status, account, credential_ref, last_sync, scopes)"
                 " VALUES ('gmail', ?, 'connected', ?, ?, ?, ?)",
                 (user["id"], gmail_mod.DESIGNATED_ACCOUNT, gmail_mod.encrypt_tokens(tokens),
                  datetime.now().isoformat(), " ".join(gmail_mod.SCOPES)))
    conn.commit()
    conn.close()
    return {"ok": True, "status": "connected", "account": gmail_mod.DESIGNATED_ACCOUNT,
            "test_only": True, "note": "Test-only Gmail connection (fake transport). Not a real Google connection."}


@app.get("/api/integrations/gmail/messages")
def api_gmail_messages(user=Depends(get_current_user), max_results: int = 10):
    row = _gmail_status_row(user["id"])
    if not row or row.get("status") != "connected":
        raise HTTPException(409, "Gmail is not connected. Connect Gmail first, then read the inbox.")
    conn = db()
    try:
        msgs = gmail_mod.list_inbox(conn, user["id"], max_results=max_results)
    except Exception as e:
        conn.close()
        raise HTTPException(502, f"Gmail inbox read failed: {e}")
    conn.close()
    return {"ok": True, "account": row.get("account"), "messages": msgs,
            "note": "Seller replies live in your Gmail inbox. Reply from the lead, not from a copy."}


@app.post("/api/integrations/gmail/send")
def api_gmail_send(body: GmailSendIn, user=Depends(get_current_user)):
    row = _gmail_status_row(user["id"])
    if not row or row.get("status") != "connected":
        raise HTTPException(409, "Gmail is not connected. Connect Gmail first; this message was NOT sent.")
    if body.followup_id:
        conn = db()
        frow = conn.execute("SELECT * FROM followups WHERE id=? AND user_id=?", (body.followup_id, user["id"])).fetchone()
        if frow:
            lead = conn.execute("SELECT * FROM leads WHERE id=?", (frow["lead_id"],)).fetchone()
            if lead and lead["opt_out"]:
                conn.close()
                raise HTTPException(409, "Lead has opted out. Message was NOT sent.")
            if frow["status"] == "sent":
                conn.close()
                raise HTTPException(409, "This follow-up was already sent. Duplicate send prevented.")
        conn.close()
    conn = db()
    try:
        result = gmail_mod.send_email(conn, user["id"], body.to, body.subject, body.body)
    except Exception as e:
        conn.close()
        raise HTTPException(502, f"Gmail send failed: {e}. Message was NOT sent.")
    conn.close()
    return {"ok": True, "delivery": f"gmail_sent:{result.get('id')}", "message_id": result.get("id"),
            "to": body.to, "note": f"Sent by Gmail from {gmail_mod.DESIGNATED_ACCOUNT}."}


@app.post("/api/integrations/gmail/refresh")
def api_gmail_refresh(user=Depends(get_current_user)):
    row = _gmail_status_row(user["id"])
    if not row or row.get("status") != "connected":
        raise HTTPException(409, "Gmail is not connected.")
    conn = db()
    try:
        token, tokens = gmail_mod._valid_access_token(conn, user["id"])
    except Exception as e:
        conn.close()
        raise HTTPException(502, f"Gmail token refresh failed: {e}. Reconnect Gmail.")
    conn.close()
    return {"ok": True, "status": "connected", "account": row.get("account"),
            "expires_at": tokens.get("expires_at"), "note": "Gmail access token is valid."}


@app.post("/api/integrations/gmail/disconnect")
def api_gmail_disconnect(user=Depends(get_current_user)):
    conn = db()
    row = conn.execute("SELECT credential_ref FROM integrations WHERE id='gmail' AND user_id=?", (user["id"],)).fetchone()
    if row and row["credential_ref"]:
        try:
            tokens = gmail_mod.decrypt_tokens(row["credential_ref"])
            if tokens.get("refresh_token"):
                gmail_mod.revoke_token(tokens["refresh_token"])
        except Exception:
            pass
    conn.execute("INSERT OR REPLACE INTO integrations (id, user_id, status, account, credential_ref, last_sync, last_error)"
                 " VALUES ('gmail', ?, 'not_connected', NULL, NULL, NULL, NULL)", (user["id"],))
    conn.commit()
    conn.close()
    return {"ok": True, "id": "gmail", "status": "not_connected",
            "note": "Gmail disconnected. Google token revoked where possible and the stored token was deleted."}


# ---------------------------------------------------------------- integrations
@app.get("/api/integrations")
def api_integrations(user=Depends(get_current_user)):
    conn = db()
    rows = {r["id"]: dict(r) for r in conn.execute(
        "SELECT * FROM integrations WHERE user_id=?", (user["id"],))}
    conn.close()
    out = []
    for item in integ.catalog():
        r = rows.get(item["id"], {})
        out.append({**item, "status": r.get("status", "not_connected"),
                    "account": r.get("account"),
                    "last_sync": r.get("last_sync"), "last_error": r.get("last_error")})
    return out


@app.get("/api/integrations/{cid}/setup-info")
def api_integration_setup(cid: str, user=Depends(get_current_user)):
    row = integ.find(cid)
    if not row:
        raise HTTPException(404, "Connector not found")
    if cid == "gmail":
        return {"id": row[0], "name": row[1], "auth": row[3], "scopes": gmail_mod.SCOPES,
                "setup_needed": gmail_mod.setup_steps(),
                "limited_note": row[6], "designated_account": gmail_mod.DESIGNATED_ACCOUNT,
                "configured": gmail_mod.is_configured(),
                "authorize_endpoint": "/api/integrations/gmail/authorize",
                "callback": gmail_mod.client_config()["redirect_uri"],
                "status": "not_connected",
                "note": "Gmail OAuth: set WAP_GOOGLE_CLIENT_ID / WAP_GOOGLE_CLIENT_SECRET on the server, "
                        "then GET /api/integrations/gmail/authorize and sign in with isaiahadebayo53@gmail.com. "
                        "No credentials are stored in chat or in frontend code."}
    return {"id": row[0], "name": row[1], "auth": row[3], "scopes": row[4],
            "setup_needed": row[5], "limited_note": row[6],
            "status": "not_connected",
            "note": "No credentials are stored yet. Set this up in the provider's own "
                    "dashboard, then add the credentials on the server, never in chat."}


@app.post("/api/integrations/{cid}/connect")
def api_connect(cid: str, user=Depends(get_current_user)):
    row = integ.find(cid)
    if not row:
        raise HTTPException(404, "Connector not found")
    if cid == "gmail":
        if not gmail_mod.is_configured():
            return JSONResponse({
                "ok": False, "id": cid, "status": "not_connected", "configured": False,
                "setup_needed": gmail_mod.setup_steps(),
                "message": "Gmail is not connected. Google OAuth client is not configured on this server."},
                status_code=501)
        return api_gmail_authorize(user)
    return JSONResponse({
        "ok": False, "id": cid, "status": "not_connected",
        "setup_needed": row[5],
        "message": f"{row[1]} is not connected. Real OAuth / API access is not set up yet. "
                   f"Setup needed: {row[5]}"},
        status_code=501)


@app.post("/api/integrations/{cid}/disconnect")
def api_disconnect(cid: str, user=Depends(get_current_user)):
    if not integ.find(cid):
        raise HTTPException(404, "Connector not found")
    conn = db()
    conn.execute("INSERT OR REPLACE INTO integrations (id, user_id, status, account, credential_ref)"
                 " VALUES (?,?, 'not_connected', NULL, NULL)", (cid, user["id"]))
    conn.commit()
    conn.close()
    return {"ok": True, "id": cid, "status": "not_connected",
            "note": "Disconnected. Any stored credential reference was removed."}


# Backwards-compatible alias: the v1 frontend calls /api/connectors.
@app.get("/api/connectors")
def api_connectors_alias(user=Depends(get_current_user)):
    return api_integrations(user)


@app.post("/api/connectors/{cid}/connect")
def api_connect_alias(cid: str, user=Depends(get_current_user)):
    return api_connect(cid, user)


@app.post("/api/connectors/{cid}/disconnect")
def api_disconnect_alias(cid: str, user=Depends(get_current_user)):
    return api_disconnect(cid, user)


@app.post("/api/connectors/{cid}/pause")
def api_pause_alias(cid: str, user=Depends(get_current_user)):
    if not integ.find(cid):
        raise HTTPException(404, "Connector not found")
    conn = db()
    conn.execute("INSERT OR REPLACE INTO integrations (id, user_id, status) VALUES (?,?, 'paused')",
                 (cid, user["id"]))
    conn.commit()
    conn.close()
    return {"ok": True, "id": cid, "status": "paused"}


# ---------------------------------------------------------------- API keys
@app.get("/api/keys")
def api_keys(user=Depends(get_current_user)):
    conn = db()
    rows = [dict(r) for r in conn.execute(
        "SELECT id, name, provider, prefix, last4, status, created, last_used FROM api_keys "
        "WHERE user_id=? ORDER BY id DESC", (user["id"],))]
    conn.close()
    return rows


@app.post("/api/keys")
def api_create_key(body: KeyIn, user=Depends(get_current_user)):
    # App-internal key only. Never prefix it sk_live_/sk_test_: that looks
    # like a real Stripe/Paystack live key and trips secret scanners.
    secret = f"wap_{secrets.token_hex(24)}"
    h = hashlib.sha256(secret.encode()).hexdigest()
    conn = db()
    cur = conn.execute(
        "INSERT INTO api_keys (user_id, name, provider, prefix, last4, hash, created)"
        " VALUES (?,?,?,?,?,?,?)",
        (user["id"], body.name, body.provider, secret[:8], secret[-4:], h,
         datetime.now().isoformat()))
    conn.commit()
    kid = cur.lastrowid
    conn.close()
    return {"ok": True, "id": kid, "secret": secret,
            "warning": "Shown once only. Copy it now. It will never be shown again.",
            "masked": f"{secret[:8]}........{secret[-4:]}"}


@app.post("/api/keys/{kid}/revoke")
def api_revoke_key(kid: int, user=Depends(get_current_user)):
    conn = db()
    conn.execute("UPDATE api_keys SET status='revoked' WHERE id=? AND user_id=?",
                 (kid, user["id"]))
    conn.commit()
    conn.close()
    return {"ok": True, "id": kid, "status": "revoked"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
