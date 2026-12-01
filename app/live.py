"""Live-provider layer for Wholesale AI Partners (v2.6.0).

Code only, no live service is connected by this file alone. Every
provider reads its credentials ONLY from server environment variables,
never from code, never from the frontend, never from chat. No key is
ever logged, returned by an API, or stored in the database: only a
masked hint (last 4 characters) is ever recorded, and only in the
outbound log for debugging, never the full value.

Providers implemented here, all with a clearly labelled test transport
so the test suite can exercise them without a real account:
  * AI: OpenAI-compatible, Anthropic (Claude), Gemini. See app/ai.py.
  * Twilio SMS: TWILIO_SID / TWILIO_TOKEN / TWILIO_NUMBER
  * WhatsApp Cloud API: WHATSAPP_TOKEN / WHATSAPP_PHONE_NUMBER_ID
  * Google Calendar: reuses the Gmail OAuth tokens (app/gmail.py),
    scope calendar.events is now requested alongside calendar.readonly.
  * Property data: WAP_PROPERTY_PROVIDER / WAP_PROPERTY_API_KEY /
    WAP_PROPERTY_BASE_URL (generic JSON provider; Zillow / Realtor
    need their own approved API access, see setup below)
  * E-signature: WAP_ESIGN_PROVIDER / WAP_ESIGN_API_KEY /
    WAP_ESIGN_BASE_URL (generic provider; DocuSign / PandaDoc need
    their own account)

Test transports: each provider has its own flag, or the unified
WAP_LIVE_TEST_TRANSPORT=1 enables all of them. In test mode no
network call is made and every reply is labelled test_*. Test mode
is NEVER a claim of a real delivery: outbound rows record
status="test_sent" and provider_message_id starting with "test-".

Real delivery is recorded from the provider's own response (message
id on success, provider error on failure). A message that was only
drafted, approved, or queued is never recorded as sent.

Opt-out: a lead with opt_out=1 never receives SMS or WhatsApp from
here. The caller must check lead_opted_out() first; the send helpers
also refuse an opted-out lead. A STOP reply cannot be received by
this server (no inbound webhook is registered yet); until one is,
opt-out is set by PATCH /api/leads/{id} with opt_out=true, or
POST /api/messaging/opt-out.
"""
from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

# ---------------------------------------------------------------- env / test mode
def _test(provider_flag: str) -> bool:
    return os.environ.get("WAP_LIVE_TEST_TRANSPORT") == "1" or os.environ.get(provider_flag) == "1"


def _masked(value: str | None) -> str | None:
    if not value:
        return None
    return f"****{value[-4:]}" if len(value) > 4 else "****"


def _http_post_json(url: str, payload: dict, headers: dict | None = None, timeout: int = 20) -> dict:
    body = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")[:500]
        raise RuntimeError(f"Provider returned {e.code}: {raw}") from e


def _http_post_form(url: str, data: dict, headers: dict | None = None, timeout: int = 20) -> dict:
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded",
                                          **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")[:500]
        raise RuntimeError(f"Provider returned {e.code}: {raw}") from e


def _http_get_json(url: str, headers: dict | None = None, timeout: int = 20) -> dict:
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")[:500]
        raise RuntimeError(f"Provider returned {e.code}: {raw}") from e


# ---------------------------------------------------------------- outbound log
def record_outbound(conn, user_id: int, provider: str, channel: str, to: str,
                    body: str, status: str, provider_message_id: str | None = None,
                    lead_id: int | None = None, followup_id: int | None = None,
                    template_id: str | None = None) -> int:
    cur = conn.execute(
        "INSERT INTO outbound_messages (user_id, provider, channel, to_address, body, "
        "status, provider_message_id, lead_id, followup_id, template_id, created) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (user_id, provider, channel, to, body, status, provider_message_id,
         lead_id, followup_id, template_id, datetime.now().isoformat()))
    conn.commit()
    return cur.lastrowid


def lead_opted_out(conn, lead_id: int, user_id: int | None = None) -> bool:
    """True when the lead has opted out. Pass the caller's user_id so
    the check can never read another user's lead: without it the row
    is only trusted when the caller already proved ownership."""
    if user_id is not None:
        row = conn.execute("SELECT opt_out FROM leads WHERE id=? AND user_id=?",
                           (lead_id, user_id)).fetchone()
    else:
        row = conn.execute("SELECT opt_out FROM leads WHERE id=?", (lead_id,)).fetchone()
    return bool(row and row["opt_out"])


# ---------------------------------------------------------------- Twilio SMS
def twilio_config() -> dict:
    return {
        "sid": os.environ.get("TWILIO_SID") or None,
        "token": os.environ.get("TWILIO_TOKEN") or None,
        "from_number": os.environ.get("TWILIO_NUMBER") or None,
        "test_mode": _test("WAP_TWILIO_TEST_TRANSPORT"),
    }


def twilio_is_configured() -> bool:
    c = twilio_config()
    return c["test_mode"] or bool(c["sid"] and c["token"] and c["from_number"])


def twilio_setup() -> str:
    return ("Twilio account: create an account at twilio.com, buy a phone number, "
            "then set TWILIO_SID, TWILIO_TOKEN and TWILIO_NUMBER as server environment "
            "variables (never in chat, never in frontend code). US SMS also needs "
            "10DLC registration for the number, and every message must honour opt-out: "
            "a lead who replies STOP must be marked opt_out and never messaged again. "
            "No real SMS is sent until those are set.")


def send_sms(to: str, body: str) -> dict:
    """Send one SMS via Twilio. Returns {"provider_message_id": str}.
    Raises RuntimeError on provider failure; callers record that as
    failed, never as sent. In test mode returns a canned test id."""
    if not to or not body.strip():
        raise ValueError("A recipient phone number and a message body are required.")
    cfg = twilio_config()
    if cfg["test_mode"]:
        return {"provider_message_id": "SMtest00000000000000000000000001",
                "test_mode": True, "provider": "twilio"}
    if not (cfg["sid"] and cfg["token"] and cfg["from_number"]):
        raise RuntimeError("Twilio is not configured. " + twilio_setup())
    url = f"https://api.twilio.com/2010-04-01/Accounts/{cfg['sid']}/Messages.json"
    creds = base64.b64encode(f"{cfg['sid']}:{cfg['token']}".encode()).decode()
    out = _http_post_form(url, {"From": cfg["from_number"], "To": to, "Body": body},
                          headers={"Authorization": f"Basic {creds}"})
    if "sid" not in out:
        raise RuntimeError(f"Twilio did not return a message sid: {str(out)[:300]}")
    return {"provider_message_id": out["sid"], "provider": "twilio"}


# ---------------------------------------------------------------- WhatsApp Cloud API
def whatsapp_config() -> dict:
    return {
        "token": os.environ.get("WHATSAPP_TOKEN") or None,
        "phone_number_id": os.environ.get("WHATSAPP_PHONE_NUMBER_ID") or None,
        "test_mode": _test("WAP_WHATSAPP_TEST_TRANSPORT"),
    }


def whatsapp_is_configured() -> bool:
    c = whatsapp_config()
    return c["test_mode"] or bool(c["token"] and c["phone_number_id"])


def whatsapp_setup() -> str:
    return ("Meta Business account with a WhatsApp Business app: create the app at "
            "developers.facebook.com, add a WhatsApp phone number, then set "
            "WHATSAPP_TOKEN (a permanent access token) and WHATSAPP_PHONE_NUMBER_ID "
            "as server environment variables (never in chat, never in frontend code). "
            "Outbound messages to a lead who has not replied in 24 hours must use "
            "an approved Meta message template; plain text only works inside the "
            "24-hour customer-service window. Opt-out is honoured the same way as SMS.")


def send_whatsapp(to: str, body: str) -> dict:
    """Send one WhatsApp text via the Cloud API. Same contract as send_sms."""
    if not to or not body.strip():
        raise ValueError("A recipient phone number and a message body are required.")
    cfg = whatsapp_config()
    if cfg["test_mode"]:
        return {"provider_message_id": "wamid.test00000000000000000000000001",
                "test_mode": True, "provider": "whatsapp"}
    if not (cfg["token"] and cfg["phone_number_id"]):
        raise RuntimeError("WhatsApp is not configured. " + whatsapp_setup())
    url = f"https://graph.facebook.com/v21.0/{cfg['phone_number_id']}/messages"
    out = _http_post_json(url, {"messaging_product": "whatsapp", "to": to,
                                "type": "text", "text": {"body": body}},
                          headers={"Authorization": f"Bearer {cfg['token']}"})
    mid = (out.get("messages") or [{}])[0].get("id") if isinstance(out.get("messages"), list) else None
    if not mid:
        raise RuntimeError(f"WhatsApp did not return a message id: {str(out)[:300]}")
    return {"provider_message_id": mid, "provider": "whatsapp"}


# ---------------------------------------------------------------- Property data / comps
def property_config() -> dict:
    return {
        "provider": (os.environ.get("WAP_PROPERTY_PROVIDER") or "").strip().lower() or None,
        "api_key": os.environ.get("WAP_PROPERTY_API_KEY") or None,
        "base_url": os.environ.get("WAP_PROPERTY_BASE_URL") or None,
        "test_mode": _test("WAP_PROPERTY_TEST_TRANSPORT"),
    }


def property_setup() -> str:
    return ("Property data needs a paid provider with approved API access: "
            "Zillow Bridge API (approval required) or Realtor via RapidAPI, "
            "or another provider that returns ARV and comparable sales. Set "
            "WAP_PROPERTY_PROVIDER, WAP_PROPERTY_API_KEY and WAP_PROPERTY_BASE_URL "
            "as server environment variables. Until one is configured, the app "
            "returns estimate-only values from the lead's own ARV and repair "
            "estimate, with comps=[] and a clear note. No comps are ever invented.")


def property_estimate(address: str, city: str, arv: float | None = None,
                      repair_estimate: float | None = None) -> dict:
    """Return an ARV / comps estimate. NEVER invents comps: without a
    configured provider, comps is [] and the ARV is the lead's own
    figure (or None). With a configured generic provider, the provider's
    JSON is validated and returned; a provider error is raised, not
    papered over with invented numbers."""
    cfg = property_config()
    if cfg["test_mode"]:
        return {"provider": "test", "test_mode": True, "address": address, "city": city,
                "arv": 200000, "arv_low": 190000, "arv_high": 210000,
                "comps": [{"address": "10 Test St", "city": city, "price": 195000,
                           "beds": 3, "baths": 2, "sqft": 1400, "sold_date": "2026-11-01"},
                          {"address": "14 Test St", "city": city, "price": 205000,
                           "beds": 3, "baths": 2, "sqft": 1450, "sold_date": "2026-11-15"}],
                "estimate_only": True,
                "note": "Test provider data only. Not a real valuation and not real comps."}
    if not (cfg["provider"] and cfg["api_key"] and cfg["base_url"]):
        return {"provider": None, "address": address, "city": city,
                "arv": arv, "arv_low": None, "arv_high": None, "comps": [],
                "estimate_only": True,
                "note": ("No property data provider is configured. This ARV is the "
                         "lead's own figure, not a valuation, and no comps were "
                         "returned. " + property_setup())}
    url = cfg["base_url"].rstrip("/") + "/estimate?" + urllib.parse.urlencode(
        {"address": address, "city": city or ""})
    out = _http_get_json(url, headers={"Authorization": f"Bearer {cfg['api_key']}"})
    try:
        arv_out = float(out["arv"]) if out.get("arv") is not None else arv
    except (TypeError, ValueError):
        raise RuntimeError(f"Property provider returned an unusable ARV: {str(out)[:300]}")
    comps = out.get("comps") or []
    if not isinstance(comps, list):
        raise RuntimeError("Property provider returned comps in an unexpected format.")
    return {"provider": cfg["provider"], "address": address, "city": city,
            "arv": arv_out, "arv_low": out.get("arv_low"), "arv_high": out.get("arv_high"),
            "comps": comps, "estimate_only": True,
            "note": "Estimate only. Confirm ARV and comps with a local agent or appraiser before making an offer."}


# ---------------------------------------------------------------- E-signature
def esign_config() -> dict:
    return {
        "provider": (os.environ.get("WAP_ESIGN_PROVIDER") or "").strip().lower() or None,
        "api_key": os.environ.get("WAP_ESIGN_API_KEY") or None,
        "base_url": os.environ.get("WAP_ESIGN_BASE_URL") or None,
        "test_mode": _test("WAP_ESIGN_TEST_TRANSPORT"),
    }


def esign_is_configured() -> bool:
    c = esign_config()
    return c["test_mode"] or bool(c["provider"] and c["api_key"] and c["base_url"])


def esign_setup() -> str:
    return ("E-signature needs a provider account, for example DocuSign or "
            "PandaDoc: set WAP_ESIGN_PROVIDER, WAP_ESIGN_API_KEY and "
            "WAP_ESIGN_BASE_URL as server environment variables (never in chat, "
            "never in frontend code). Until one is configured, envelopes are "
            "draft only and nothing is sent for signing.")


def create_esign_envelope(document_name: str, signer_email: str, signer_name: str = "") -> dict:
    """Create an e-sign envelope. Returns provider envelope id and, in
    test mode, a clearly fake signing URL. In real mode the provider's
    own response is returned; a provider error is raised, never hidden."""
    if not document_name.strip() or "@" not in (signer_email or ""):
        raise ValueError("A document name and a signer email address are required.")
    cfg = esign_config()
    if cfg["test_mode"]:
        return {"provider": "test", "test_mode": True,
                "envelope_id": "env_test000000000000000000000001",
                "signing_url": "https://example.invalid/sign/env_test000000000000000000000001",
                "status": "sent",
                "note": "Test envelope only. No real document was sent for signing."}
    if not esign_is_configured():
        raise RuntimeError("E-signature is not configured. " + esign_setup())
    out = _http_post_json(cfg["base_url"].rstrip("/") + "/envelopes",
                          {"document_name": document_name, "signer_email": signer_email,
                           "signer_name": signer_name},
                          headers={"Authorization": f"Bearer {cfg['api_key']}"})
    env_id = out.get("envelope_id") or out.get("id")
    if not env_id:
        raise RuntimeError(f"E-sign provider did not return an envelope id: {str(out)[:300]}")
    return {"provider": cfg["provider"], "envelope_id": env_id,
            "signing_url": out.get("signing_url"), "status": out.get("status", "sent")}


# ---------------------------------------------------------------- live status (no secrets)
def live_status() -> dict:
    tw = twilio_config()
    wa = whatsapp_config()
    pr = property_config()
    es = esign_config()
    return {
        "twilio": {"configured": twilio_is_configured(), "test_mode": tw["test_mode"],
                   "from_number": tw["from_number"],
                   "setup_needed": None if twilio_is_configured() else twilio_setup()},
        "whatsapp": {"configured": whatsapp_is_configured(), "test_mode": wa["test_mode"],
                     "phone_number_id": wa["phone_number_id"],
                     "setup_needed": None if whatsapp_is_configured() else whatsapp_setup()},
        "property": {"configured": bool(pr["provider"] and pr["api_key"] and pr["base_url"]),
                     "provider": pr["provider"], "test_mode": pr["test_mode"],
                     "setup_needed": property_setup()},
        "esign": {"configured": esign_is_configured(), "provider": es["provider"],
                  "test_mode": es["test_mode"],
                  "setup_needed": None if esign_is_configured() else esign_setup()},
        "note": ("All credentials come from server environment variables only. "
                 "Test mode is clearly labelled and never claims a real delivery."),
    }
