"""
Wholesale AI Partners - Python + FastAPI version.
ChatGPT-like interface, chat first. Qualification (BANT, Hot 80+/Warm 50-79/Cold <50),
Day 3/7/14 follow-up, appointment booking with overlap check, pipeline,
knowledge base (keyword RAG with citations, "I don't know" fallback),
connectors as plugins, 3-day unlimited trial then $29/month,
free daily limit 3 replies / 2 outreach / 0 appointments.

Demo only: no real money, no live provider OAuth, no real AI model.
The assistant is a deterministic rule-based engine (code scores, never guesses).
Run:  ./run.sh   then open http://127.0.0.1:8000
"""
import hashlib
import json
import os
import re
import secrets
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE = Path(__file__).resolve().parent
DB_PATH = BASE / "data.db"
KB_DIR = BASE / "kb"
STATIC_DIR = BASE / "static"

TRIAL_DAYS = 3
FREE_LIMITS = {"replies": 3, "outreach": 2, "appointments": 0}
PRO_PRICE = 29

app = FastAPI(title="Wholesale AI Partners", version="1.0.0")

# ---------------------------------------------------------------- database
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = db()
    c = conn.cursor()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS leads (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, property TEXT, city TEXT,
        motivation TEXT, timeline TEXT, condition TEXT, price TEXT,
        decision_maker TEXT, phone TEXT, channel TEXT, stage TEXT,
        score INTEGER, tier TEXT, sample INTEGER DEFAULT 0, created TEXT);
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT, conversation TEXT, role TEXT,
        text TEXT, created TEXT);
    CREATE TABLE IF NOT EXISTS followups (
        id INTEGER PRIMARY KEY AUTOINCREMENT, lead_id INTEGER, day INTEGER,
        text TEXT, status TEXT DEFAULT 'due', created TEXT);
    CREATE TABLE IF NOT EXISTS appointments (
        id INTEGER PRIMARY KEY AUTOINCREMENT, lead_id INTEGER, start TEXT,
        end TEXT, mode TEXT, status TEXT DEFAULT 'booked', created TEXT);
    CREATE TABLE IF NOT EXISTS connectors (
        id TEXT PRIMARY KEY, status TEXT, account TEXT, installed INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS api_keys (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, provider TEXT,
        prefix TEXT, last4 TEXT, hash TEXT, status TEXT DEFAULT 'active',
        created TEXT, last_used TEXT);
    CREATE TABLE IF NOT EXISTS usage (
        day TEXT PRIMARY KEY, replies INTEGER DEFAULT 0,
        outreach INTEGER DEFAULT 0, appointments INTEGER DEFAULT 0);
    """)
    conn.commit()
    # trial start on first run
    row = c.execute("SELECT value FROM settings WHERE key='trial_started'").fetchone()
    if not row:
        c.execute("INSERT INTO settings VALUES ('trial_started', ?)",
                  (date.today().isoformat(),))
        c.execute("INSERT INTO settings VALUES ('plan', 'trial')")
        conn.commit()
    if c.execute("SELECT COUNT(*) n FROM leads").fetchone()["n"] == 0:
        seed_leads(c)
        conn.commit()
    conn.close()

SAMPLE_LEADS = [
    # name, property, city, motivation, timeline, condition, price, dm, phone, channel, stage
    ("Maria Lopez", "142 Oak St", "Houston", "Inherited house, wants to sell fast",
     "This week", "Needs repairs", "Below market, flexible", "Yes", "+1 713 555 0101",
     "WhatsApp", "New"),
    ("James Carter", "88 Pine Ave", "Atlanta", "Tired landlord, tenants left",
     "This month", "Fair, some repairs", "Wants fair price", "Yes", "+1 404 555 0102",
     "Gmail", "Contacted"),
    ("Priya Shah", "9 Desert Rd", "Phoenix", "Just checking prices",
     "No rush, 6 months", "Good condition", "Wants full retail price", "No", "+1 602 555 0103",
     "Facebook", "New"),
    ("Robert Hayes", "210 Elm St", "Dallas", "Relocating for work",
     "This week", "Needs repairs", "Flexible, needs cash fast", "Yes", "+1 214 555 0104",
     "WhatsApp", "Qualified"),
    ("Angela Brooks", "55 Maple Ln", "Houston", "Divorce, needs to sell",
     "This month", "Fair", "Below market", "Yes", "+1 713 555 0105",
     "Gmail", "Contacted"),
    ("David Okafor", "301 Cedar Ct", "Atlanta", "Pre-foreclosure",
     "ASAP", "Distressed", "Flexible", "Yes", "+1 404 555 0106",
     "Facebook", "New"),
]

def seed_leads(c):
    for row in SAMPLE_LEADS:
        c.execute(
            "INSERT INTO leads (name, property, city, motivation, timeline, condition,"
            " price, decision_maker, phone, channel, stage, score, tier, sample, created)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,NULL,1,?)",
            (*row, datetime.now().isoformat()))

# ---------------------------------------------------------------- connectors
CONNECTORS = [
    ("gmail", "Gmail", "Read and send seller email", "oauth",
     ["gmail.readonly", "gmail.send"]),
    ("google_calendar", "Google Calendar", "Check when you are free and book seller calls", "oauth",
     ["calendar.freebusy", "calendar.events.owned"]),
    ("facebook", "Facebook", "Post and reply on your Page", "oauth",
     ["pages_show_list", "pages_manage_posts", "pages_manage_engagement"]),
    ("whatsapp", "WhatsApp Business", "Message sellers on WhatsApp", "oauth",
     ["whatsapp_business_messaging", "whatsapp_business_management"]),
    ("instagram", "Instagram", "Reply to DMs and comments", "oauth",
     ["instagram_business_basic", "instagram_business_manage_messages"]),
    ("linkedin", "LinkedIn", "Post and share (draft only, no cold outreach)", "oauth",
     ["openid", "profile", "email", "w_member_social"]),
    ("tiktok", "TikTok", "Post videos and read comments", "oauth",
     ["user.info.basic", "video.upload", "video.publish"]),
    ("ghl", "GoHighLevel", "Sync leads to your CRM", "api_key", ["crm.read", "crm.write"]),
    ("stripe", "Stripe", "Take $29/month payments", "api_key", ["payments.read", "payments.write"]),
    ("paystack", "Paystack", "Take naira payments", "api_key", ["payments.read", "payments.write"]),
    ("flutterwave", "Flutterwave", "Take naira payments", "api_key", ["payments.read", "payments.write"]),
    ("supabase", "Supabase", "Database and auth", "api_key", ["db.read", "db.write"]),
    ("firebase", "Firebase", "Push notifications", "api_key", ["messaging.send"]),
    ("twilio", "Twilio", "Send SMS", "api_key", ["sms.send"]),
    ("sendgrid", "SendGrid", "Send email", "api_key", ["mail.send"]),
    ("calendly", "Calendly", "Book seller calls", "oauth",
     ["users:read", "scheduled_events:read", "scheduled_events:write"]),
    ("calcom", "Cal.com", "Book seller calls", "api_key", ["bookings.read", "bookings.write"]),
    ("hubspot", "HubSpot", "Sync leads to HubSpot CRM", "oauth", ["crm.objects.contacts.read", "crm.objects.contacts.write"]),
    ("n8n", "n8n", "Automations and workflows", "api_key", ["workflows.execute"]),
    ("zapier", "Zapier", "Connect 5,000+ apps", "oauth", ["zapier.connect"]),
    ("openai", "OpenAI", "AI model", "api_key", ["model.chat"]),
    ("claude", "Claude", "AI model", "api_key", ["model.chat"]),
    ("gemini", "Gemini", "AI model", "api_key", ["model.chat"]),
    ("mistral", "Mistral", "AI model", "api_key", ["model.chat"]),
]

def connector_rows():
    conn = db()
    rows = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM connectors")}
    conn.close()
    out = []
    for cid, name, purpose, auth, scopes in CONNECTORS:
        r = rows.get(cid, {})
        out.append({
            "id": cid, "name": name, "purpose": purpose, "auth": auth,
            "scopes": scopes,
            "status": r.get("status", "disconnected"),
            "account": r.get("account"),
            "installed": bool(r.get("installed", 0)),
            "limited": cid in ("linkedin", "instagram", "tiktok"),
            "limited_note": ("LinkedIn: draft plus human send only, no cold outreach via the official API."
                             if cid == "linkedin" else
                             "Auto-messaging needs official API verification." if cid in ("instagram", "tiktok") else None),
        })
    return out

# ---------------------------------------------------------------- plan / limits
def plan_state():
    conn = db()
    s = {r["key"]: r["value"] for r in conn.execute("SELECT * FROM settings")}
    conn.close()
    started = date.fromisoformat(s["trial_started"])
    days_left = TRIAL_DAYS - (date.today() - started).days
    plan = s.get("plan", "trial")
    if plan == "pro":
        return {"plan": "pro", "days_left": None, "limits": None}
    if days_left > 0:
        return {"plan": "trial", "days_left": days_left, "limits": None}
    return {"plan": "free", "days_left": 0, "limits": FREE_LIMITS}

def today_usage():
    conn = db()
    row = conn.execute("SELECT * FROM usage WHERE day=?", (date.today().isoformat(),)).fetchone()
    conn.close()
    if not row:
        return {"replies": 0, "outreach": 0, "appointments": 0}
    return {"replies": row["replies"], "outreach": row["outreach"],
            "appointments": row["appointments"]}

def bump_usage(kind):
    conn = db()
    today = date.today().isoformat()
    conn.execute("INSERT OR IGNORE INTO usage (day) VALUES (?)", (today,))
    conn.execute(f"UPDATE usage SET {kind} = {kind} + 1 WHERE day=?", (today,))
    conn.commit()
    conn.close()

def limit_hit(kind):
    st = plan_state()
    if st["plan"] in ("trial", "pro"):
        return False
    return today_usage()[kind] >= FREE_LIMITS[kind]

def paywall_message(kind):
    u = today_usage()
    return (f"You have used {u[kind]} of {FREE_LIMITS[kind]} free {kind} today. "
            f"Upgrade to $29/month for unlimited. Your leads and appointments are safe, "
            f"nothing is deleted.")

# ---------------------------------------------------------------- BANT scoring
def score_lead(lead):
    """Deterministic BANT score, 25 points each. Code scores, never the model."""
    mot, tl, cond, price = (lead.get("motivation") or "").lower(), \
        (lead.get("timeline") or "").lower(), (lead.get("condition") or "").lower(), \
        (lead.get("price") or "").lower()
    score = 0
    if any(w in mot for w in ("inherit", "divorce", "foreclos", "tired landlord", "relocat", "sell fast")):
        score += 25
    elif "check" in mot or "just" in mot:
        score += 0
    else:
        score += 12
    if any(w in tl for w in ("asap", "this week")):
        score += 25
    elif "this month" in tl:
        score += 15
    else:
        score += 0
    if any(w in cond for w in ("distress", "repair")):
        score += 25
    elif "fair" in cond:
        score += 15
    else:
        score += 5
    if any(w in price for w in ("below market", "flexible", "cash fast")):
        score += 25
    elif "fair" in price:
        score += 12
    else:
        score += 0
    tier = "Hot" if score >= 80 else "Warm" if score >= 50 else "Cold"
    reasons = {"Hot": "Motivated seller, soon, and flexible on price. Call first.",
               "Warm": "Some motivation. Follow up, do not push.",
               "Cold": "Not ready. Put in nurture, check back later."}
    return score, tier, reasons[tier]

# ---------------------------------------------------------------- knowledge base
def kb_search(query):
    """Keyword retrieval over app/kb/*.md. Citations, or 'I don't know'."""
    words = [w for w in re.findall(r"[a-z]+", query.lower()) if len(w) > 3]
    hits = []
    if KB_DIR.exists():
        for f in sorted(KB_DIR.glob("*.md")):
            text = f.read_text()
            title = text.splitlines()[0].lstrip("# ").strip()
            hay = text.lower()
            n = sum(hay.count(w) for w in words)
            if n:
                snippet = next((l.strip() for l in text.splitlines()
                                if l.strip() and not l.startswith("#")), "")
                hits.append({"file": f.name, "title": title, "score": n, "snippet": snippet})
    hits.sort(key=lambda h: -h["score"])
    return hits[:3]

# ---------------------------------------------------------------- models
class ChatIn(BaseModel):
    text: str
    conversation: str = "main"

class LeadIn(BaseModel):
    name: str
    property: str = ""
    city: str = ""
    motivation: str = ""
    timeline: str = ""
    condition: str = ""
    price: str = ""
    decision_maker: str = "Yes"
    phone: str = ""
    channel: str = "WhatsApp"

class AppointmentIn(BaseModel):
    lead_id: int
    start: str  # ISO datetime
    mode: str = "Phone call"

class FollowupSend(BaseModel):
    followup_id: int
    approve: bool = True

class KeyIn(BaseModel):
    name: str
    provider: str

class ConnectIn(BaseModel):
    account: str = ""

def lead_dict(r):
    d = dict(r)
    return d

# ---------------------------------------------------------------- app wiring
@app.on_event("startup")
def startup():
    init_db()

@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

@app.get("/api/plan")
def api_plan():
    st = plan_state()
    return {**st, "usage": today_usage(), "price": PRO_PRICE}

@app.post("/api/upgrade")
def api_upgrade():
    conn = db()
    conn.execute("INSERT OR REPLACE INTO settings VALUES ('plan','pro')")
    conn.commit(); conn.close()
    return {"ok": True, "plan": "pro", "note": "Demo checkout. No real money was taken."}

@app.get("/api/leads")
def api_leads():
    conn = db()
    rows = [lead_dict(r) for r in conn.execute("SELECT * FROM leads ORDER BY id")]
    conn.close()
    return rows

@app.post("/api/leads")
def api_add_lead(body: LeadIn):
    conn = db()
    cur = conn.execute(
        "INSERT INTO leads (name, property, city, motivation, timeline, condition, price,"
        " decision_maker, phone, channel, stage, score, tier, sample, created)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,'New',NULL,NULL,0,?)",
        (body.name, body.property, body.city, body.motivation, body.timeline,
         body.condition, body.price, body.decision_maker, body.phone, body.channel,
         datetime.now().isoformat()))
    conn.commit()
    lid = cur.lastrowid
    conn.close()
    return {"ok": True, "id": lid}

@app.post("/api/leads/{lead_id}/qualify")
def api_qualify(lead_id: int):
    conn = db()
    row = conn.execute("SELECT * FROM leads WHERE id=?", (lead_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(404, "Lead not found")
    lead = dict(row)
    score, tier, reason = score_lead(lead)
    conn.execute("UPDATE leads SET score=?, tier=?, stage='Qualified' WHERE id=?",
                 (score, tier, lead_id))
    conn.commit(); conn.close()
    return {"ok": True, "id": lead_id, "score": score, "tier": tier, "reason": reason}

@app.get("/api/pipeline")
def api_pipeline():
    conn = db()
    rows = [lead_dict(r) for r in conn.execute("SELECT * FROM leads ORDER BY id")]
    conn.close()
    stages = ["New", "Contacted", "Qualified", "Appointment Booked",
              "Offer / Negotiation", "Under Contract", "Closed", "Lost / Not Now"]
    return {s: [l for l in rows if l["stage"] == s] for s in stages}

@app.get("/api/followups")
def api_followups():
    conn = db()
    rows = [dict(r) for r in conn.execute(
        "SELECT f.*, l.name AS lead_name FROM followups f JOIN leads l ON l.id=f.lead_id ORDER BY f.day")]
    conn.close()
    return rows

@app.post("/api/followups/generate/{lead_id}")
def api_gen_followups(lead_id: int):
    conn = db()
    lead = conn.execute("SELECT * FROM leads WHERE id=?", (lead_id,)).fetchone()
    if not lead:
        conn.close()
        raise HTTPException(404, "Lead not found")
    name = lead["name"]
    drafts = {
        3: f"Hi {name}, just checking in. I saw your note about the house and I wanted to help, not push. Is this week still a good time to talk for 10 minutes?",
        7: f"Hi {name}, many sellers in your area found it helps to know what a cash offer could look like, with no pressure. Would you like me to share a simple range?",
        14: f"Hi {name}, I will keep this short. If the timing is not right, that is fine, I can check back in a few months. Just reply YES if you want me to keep you on my list.",
    }
    out = []
    for day, text in drafts.items():
        cur = conn.execute("INSERT INTO followups (lead_id, day, text, created) VALUES (?,?,?,?)",
                           (lead_id, day, text, datetime.now().isoformat()))
        out.append({"id": cur.lastrowid, "day": day, "text": text, "status": "due"})
    conn.commit(); conn.close()
    return out

@app.post("/api/followups/send")
def api_send_followup(body: FollowupSend):
    if not body.approve:
        return {"ok": False, "note": "Not sent. Draft kept."}
    if limit_hit("outreach"):
        return JSONResponse({"ok": False, "paywall": True,
                             "message": paywall_message("outreach")}, status_code=402)
    conn = db()
    row = conn.execute("SELECT * FROM followups WHERE id=?", (body.followup_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(404, "Follow-up not found")
    conn.execute("UPDATE followups SET status='sent' WHERE id=?", (body.followup_id,))
    conn.commit(); conn.close()
    bump_usage("outreach")
    return {"ok": True, "status": "sent", "note": "Draft approved and sent (demo, no real message sent)."}

@app.get("/api/appointments")
def api_appointments():
    conn = db()
    rows = [dict(r) for r in conn.execute(
        "SELECT a.*, l.name AS lead_name FROM appointments a JOIN leads l ON l.id=a.lead_id ORDER BY a.start")]
    conn.close()
    return rows

@app.post("/api/appointments")
def api_book(body: AppointmentIn):
    if limit_hit("appointments"):
        return JSONResponse({"ok": False, "paywall": True,
                             "message": paywall_message("appointments")}, status_code=402)
    try:
        start = datetime.fromisoformat(body.start)
    except ValueError:
        raise HTTPException(400, "start must be ISO datetime, e.g. 2026-11-29T15:00:00")
    end = start + timedelta(minutes=30)
    conn = db()
    clash = conn.execute(
        "SELECT id FROM appointments WHERE status='booked' AND start < ? AND end > ?",
        (end.isoformat(), start.isoformat())).fetchone()
    if clash:
        conn.close()
        raise HTTPException(409, "That time is already booked. Pick another time.")
    cur = conn.execute(
        "INSERT INTO appointments (lead_id, start, end, mode, created) VALUES (?,?,?,?,?)",
        (body.lead_id, start.isoformat(), end.isoformat(), body.mode, datetime.now().isoformat()))
    conn.execute("UPDATE leads SET stage='Appointment Booked' WHERE id=?", (body.lead_id,))
    conn.commit()
    aid = cur.lastrowid
    conn.close()
    bump_usage("appointments")
    return {"ok": True, "id": aid, "start": start.isoformat(), "end": end.isoformat(),
            "note": "Booked. Reminder will be sent before the call (demo)."}

# ---------------------------------------------------------------- connectors
@app.get("/api/connectors")
def api_connectors():
    return connector_rows()

@app.post("/api/connectors/{cid}/connect")
def api_connect(cid: str, body: ConnectIn):
    if cid not in [c[0] for c in CONNECTORS]:
        raise HTTPException(404, "Connector not found")
    account = body.account or f"connected@{cid}.example"
    conn = db()
    conn.execute("INSERT OR REPLACE INTO connectors VALUES (?,?,?,1)",
                 (cid, "connected", account))
    conn.commit(); conn.close()
    # The fix from section 4: after connect, go straight to chat.
    return {"ok": True, "id": cid, "status": "connected", "account": account,
            "redirect_to_chat": True,
            "message": f"{cid} connected. Taking you to the chat."}

@app.post("/api/connectors/{cid}/disconnect")
def api_disconnect(cid: str):
    conn = db()
    conn.execute("INSERT OR REPLACE INTO connectors VALUES (?,?,?,1)",
                 (cid, "disconnected", None))
    conn.commit(); conn.close()
    return {"ok": True, "id": cid, "status": "disconnected",
            "note": "Disconnected. Tokens deleted. Nothing else changed."}

@app.post("/api/connectors/{cid}/pause")
def api_pause(cid: str):
    conn = db()
    conn.execute("UPDATE connectors SET status='paused' WHERE id=?", (cid,))
    conn.commit(); conn.close()
    return {"ok": True, "id": cid, "status": "paused"}

# ---------------------------------------------------------------- API keys
@app.get("/api/keys")
def api_keys():
    conn = db()
    rows = [dict(r) for r in conn.execute(
        "SELECT id, name, provider, prefix, last4, status, created, last_used FROM api_keys ORDER BY id DESC")]
    conn.close()
    return rows

@app.post("/api/keys")
def api_create_key(body: KeyIn):
    secret = f"sk_live_{secrets.token_hex(12)}"
    h = hashlib.sha256(secret.encode()).hexdigest()
    conn = db()
    cur = conn.execute(
        "INSERT INTO api_keys (name, provider, prefix, last4, hash, created)"
        " VALUES (?,?,?,?,?,?)",
        (body.name, body.provider, secret[:8], secret[-4:], h, datetime.now().isoformat()))
    conn.commit()
    kid = cur.lastrowid
    conn.close()
    return {"ok": True, "id": kid, "secret": secret,
            "warning": "Shown once only. Copy it now. It will never be shown again.",
            "masked": f"{secret[:8]}........{secret[-4:]}"}

@app.post("/api/keys/{kid}/revoke")
def api_revoke_key(kid: int):
    conn = db()
    conn.execute("UPDATE api_keys SET status='revoked' WHERE id=?", (kid,))
    conn.commit(); conn.close()
    return {"ok": True, "id": kid, "status": "revoked"}

# ---------------------------------------------------------------- knowledge base
@app.get("/api/kb")
def api_kb(q: str = ""):
    if not q:
        return [{"file": f.name, "title": f.read_text().splitlines()[0].lstrip("# ").strip()}
                for f in sorted(KB_DIR.glob("*.md"))]
    return kb_search(q)

# ---------------------------------------------------------------- chat
@app.get("/api/chat/{conversation}")
def api_history(conversation: str):
    conn = db()
    rows = [dict(r) for r in conn.execute(
        "SELECT role, text, created FROM messages WHERE conversation=? ORDER BY id",
        (conversation,))]
    conn.close()
    return rows

@app.post("/api/chat")
def api_chat(body: ChatIn):
    text = body.text.strip()
    if not text:
        raise HTTPException(400, "Empty message")
    if re.search(r"(sk-|sk_live_|AIza|AQ\.)[A-Za-z0-9_\-]{8,}", text):
        return {"reply": "Do not paste keys in chat. Add them in Settings > API Keys, and rotate the pasted key at the provider.",
                "blocked": True}
    if limit_hit("replies"):
        return JSONResponse({"reply": paywall_message("replies"), "paywall": True}, status_code=402)
    conn = db()
    conn.execute("INSERT INTO messages (conversation, role, text, created) VALUES (?,?,?,?)",
                 (body.conversation, "user", text, datetime.now().isoformat()))
    conn.commit()
    low = text.lower()
    reply = None
    actions = []

    if "hot lead" in low or "show my hot" in low:
        rows = conn.execute("SELECT * FROM leads WHERE tier='Hot'").fetchall()
        if not rows:
            rows = conn.execute("SELECT * FROM leads").fetchall()
            scored = []
            for r in rows:
                s, t, _ = score_lead(dict(r))
                scored.append((s, t, dict(r)))
            hot = [x for x in scored if x[1] == "Hot"]
        else:
            hot = [(r["score"], "Hot", dict(r)) for r in rows]
        if hot:
            lines = [f"{h[2]['name']} - {h[2]['property']}, {h[2]['city']} - {h[1]} ({h[0]}/100). {h[2]['motivation']}."
                     for h in hot]
            reply = "Here are your hot leads:\n" + "\n".join(lines) + "\n\nWant me to draft a follow-up for the first one?"
        else:
            reply = "No hot leads yet. Your sample leads are mostly Warm and Cold. Want me to qualify one for you?"
    elif "qualify" in low:
        row = conn.execute("SELECT * FROM leads WHERE tier IS NULL ORDER BY id LIMIT 1").fetchone()
        if not row:
            row = conn.execute("SELECT * FROM leads ORDER BY id LIMIT 1").fetchone()
        lead = dict(row)
        score, tier, reason = score_lead(lead)
        conn.execute("UPDATE leads SET score=?, tier=?, stage='Qualified' WHERE id=?",
                     (score, tier, lead["id"]))
        conn.commit()
        reply = (f"{lead['name']} - {lead['property']}, {lead['city']}\n"
                 f"Score: {score}/100 - {tier}\n{reason}\n"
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
                 "Approve it and I will send it, or tell me to edit it.")
        actions = [{"label": "Approve and send", "action": "approve_followup"},
                   {"label": "Edit it", "action": "edit"}]
    elif "book" in low or "appointment" in low:
        reply = ("I can book a call in chat. Pick a time and I will check it is free first, "
                 "so there is no double booking. For example: tomorrow at 3pm, or Friday at 10am.\n\n"
                 "Tell me the lead name and the time, or open Appointments in the sidebar.")
    elif "missed" in low:
        reply = ("Morning missed-lead briefing: no new missed calls in the demo data. "
                 "When a seller calls and you miss it, I text them back in about 30 to 45 seconds "
                 "with a booking link, and I log it for you.")
    elif any(w in low for w in ("price", "trial", "cost", "service area", "area", "how much", "refund", "cancel")):
        hits = kb_search(text)
        if hits:
            h = hits[0]
            reply = f"From the knowledge base, {h['title']} ({h['file']}):\n{h['snippet']}"
        else:
            reply = "I do not have that in our guide, so I will not guess. I can connect you to a human, or you can ask me about the trial, the price, or the service area."
    else:
        reply = ("I am your assistant for wholesaling. I can qualify a seller, draft a follow-up, "
                 "book an appointment, or show your hot leads.\n\n"
                 "Try one of these: \"Qualify this seller\", \"Draft a follow-up\", "
                 "\"Book an appointment\", or \"Show my hot leads\".")

    conn.execute("INSERT INTO messages (conversation, role, text, created) VALUES (?,?,?,?)",
                 (body.conversation, "assistant", reply, datetime.now().isoformat()))
    conn.commit(); conn.close()
    bump_usage("replies")
    return {"reply": reply, "actions": actions, "usage": today_usage(), "plan": plan_state()}

@app.get("/api/health")
def health():
    return {"ok": True, "plan": plan_state(), "usage": today_usage()}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
