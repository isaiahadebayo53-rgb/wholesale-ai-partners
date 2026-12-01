"""Real Gmail connector for Wholesale AI Partners.

Uses Google's official OAuth 2.0 endpoints only, nothing fabricated:
  authorize: https://accounts.google.com/o/oauth2/v2/auth
  token:     https://oauth2.googleapis.com/token
  revoke:    https://oauth2.googleapis.com/revoke
  API:       https://gmail.googleapis.com/gmail/v1/users/me/...

Designated account (user instruction, 2026-11-30): isaiahadebayo53@gmail.com.
The callback verifies the Google profile email matches that account and
rejects a consent given with a different Google account, so the app can
never silently send as the wrong mailbox.

Credentials: the Google Cloud OAuth client ID / secret are read ONLY from
server environment variables WAP_GOOGLE_CLIENT_ID / WAP_GOOGLE_CLIENT_SECRET
(and WAP_GOOGLE_REDIRECT_URI, default
http://127.0.0.1:8000/api/integrations/gmail/callback). They are never in
frontend code, never in localStorage, never in this file, never in chat.
If they are not set, the connector honestly reports not_configured and
/api/integrations/gmail/connect returns 501 with the exact setup steps.

Tokens: stored server-side only, in the integrations table's
credential_ref column, encrypted (see encrypt_tokens). The API never
returns a token, a refresh token, or the encrypted blob to the frontend:
GET /api/integrations only returns status / account / last_sync /
last_error. Disconnect revokes the refresh token at Google, then deletes
the stored blob.

Sending: only an approved follow-up, only to a lead that has not opted
out, only when Gmail is connected. Delivery is recorded from Google's
response (message id on success, provider error on failure); a draft or
an approved-but-unsent follow-up is never reported as sent.

Test transport: when WAP_GMAIL_TEST_TRANSPORT=1, Google calls are
replaced by a clearly labelled in-process fake that returns canned
responses for isaiahadebayo53@gmail.com. This exists only so the test
suite can exercise the connector end to end without a real Google
consent; it is never a claim of a real connection. The test-only
connect endpoint in app/main.py is additionally gated on
WAP_ALLOW_TEST_ACTIVATE=1 (the same flag as the test-only Pro activation).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from email.message import EmailMessage
from pathlib import Path

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me"
PROFILE_URL = GMAIL_API + "/profile"

# Full scope URLs (Google's documented scopes). gmail.readonly + gmail.send
# are what Gmail needs; calendar.readonly + calendar.events are what
# Google Calendar sync needs (v2.6.0): free/busy read and event create.
# Note: adding calendar.events changes the OAuth consent, so a user who
# connected Gmail before v2.6.0 must reconnect to grant the new scope.
SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/calendar.events",
]
CALENDAR_API = "https://www.googleapis.com/calendar/v3/calendars/primary/events"

DESIGNATED_ACCOUNT = "isaiahadebayo53@gmail.com"
DEFAULT_REDIRECT_URI = "http://127.0.0.1:8000/api/integrations/gmail/callback"


def client_config():
    """OAuth client config from server env only. Returns None values when
    not configured, so callers can report not_configured honestly."""
    return {
        "client_id": os.environ.get("WAP_GOOGLE_CLIENT_ID") or None,
        "client_secret": os.environ.get("WAP_GOOGLE_CLIENT_SECRET") or None,
        "redirect_uri": os.environ.get("WAP_GOOGLE_REDIRECT_URI") or DEFAULT_REDIRECT_URI,
    }


def is_configured() -> bool:
    cfg = client_config()
    return bool(cfg["client_id"] and cfg["client_secret"])


def setup_steps() -> str:
    return (
        "1. In Google Cloud Console (console.cloud.google.com), create a project, "
        "enable the Gmail API and the Google Calendar API. "
        "2. APIs & Services > Credentials > Create Credentials > OAuth client ID > "
        "Web application. Add Authorised redirect URI: "
        f"{client_config()['redirect_uri']}. "
        "3. Set the client ID and secret as server environment variables "
        "WAP_GOOGLE_CLIENT_ID and WAP_GOOGLE_CLIENT_SECRET (never in chat, never "
        "in frontend code), restart the server, then connect with "
        f"{DESIGNATED_ACCOUNT}. "
        "4. If Google shows an unverified-app warning, this is a new OAuth client in "
        "testing mode: add the account as a test user in the OAuth consent screen, "
        "or publish the app after Google verification."
    )


# ---------------------------------------------------------------- encryption
# Tokens at rest: HMAC-SHA256 keystream (counter mode) + HMAC tag, stdlib
# only. Key: WAP_TOKEN_SECRET if set (use a secret manager / env on a real
# server); otherwise a key file app/.token_key (0600) generated once on
# first run, so tokens survive restarts on this single server but are not
# in the database in cleartext. This is encryption at rest, not a claim
# that the key is managed by a KMS; production should set WAP_TOKEN_SECRET.
def _key_file() -> Path:
    return Path(__file__).resolve().parent / ".token_key"


def _encryption_key() -> bytes:
    env_key = os.environ.get("WAP_TOKEN_SECRET")
    if env_key:
        return hashlib.sha256(env_key.encode()).digest()
    kf = _key_file()
    if kf.exists():
        return bytes.fromhex(kf.read_text().strip())
    key = secrets.token_bytes(32)
    kf.write_text(key.hex())
    try:
        os.chmod(kf, 0o600)
    except OSError:
        pass
    return key


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    out = b""
    counter = 0
    while len(out) < length:
        out += hmac.new(key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        counter += 1
    return out[:length]


def encrypt_tokens(tokens: dict) -> str:
    """Encrypt a token dict to a base64 blob: nonce + ciphertext + HMAC tag."""
    key = _encryption_key()
    nonce = secrets.token_bytes(16)
    plain = json.dumps(tokens).encode()
    cipher = bytes(b ^ k for b, k in zip(plain, _keystream(key, nonce, len(plain))))
    tag = hmac.new(key, nonce + cipher, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(nonce + cipher + tag).decode()


def decrypt_tokens(blob: str) -> dict:
    key = _encryption_key()
    raw = base64.urlsafe_b64decode(blob.encode())
    nonce, cipher, tag = raw[:16], raw[16:-32], raw[-32:]
    if not hmac.compare_digest(tag, hmac.new(key, nonce + cipher, hashlib.sha256).digest()):
        raise ValueError("Stored Gmail token failed integrity check.")
    plain = bytes(b ^ k for b, k in zip(cipher, _keystream(key, nonce, len(cipher))))
    return json.loads(plain.decode())


# ---------------------------------------------------------------- test transport
def _test_mode() -> bool:
    return os.environ.get("WAP_GMAIL_TEST_TRANSPORT") == "1"


# ---------------------------------------------------------------- HTTP helpers
def _http_post_json(url: str, data: dict, headers: dict | None = None) -> dict:
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded",
                                          **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")[:500]
        raise RuntimeError(f"Google returned {e.code}: {raw}") from e


def _http_get_json(url: str, token: str) -> dict:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")[:500]
        raise RuntimeError(f"Google returned {e.code}: {raw}") from e


def _http_post_gmail(url: str, token: str, payload: dict) -> dict:
    body = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Authorization": f"Bearer {token}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")[:500]
        raise RuntimeError(f"Google returned {e.code}: {raw}") from e


# ---------------------------------------------------------------- OAuth flow
def build_authorize_url(state: str) -> str:
    cfg = client_config()
    if not cfg["client_id"]:
        raise RuntimeError("Google OAuth client is not configured. Set WAP_GOOGLE_CLIENT_ID / WAP_GOOGLE_CLIENT_SECRET on the server.")
    params = {
        "client_id": cfg["client_id"],
        "redirect_uri": cfg["redirect_uri"],
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "login_hint": DESIGNATED_ACCOUNT,
        "state": state,
        "include_granted_scopes": "true",
    }
    return AUTH_URL + "?" + urllib.parse.urlencode(params)


def exchange_code(code: str) -> dict:
    """Exchange an authorization code for access + refresh tokens."""
    if _test_mode():
        return {"access_token": "test-access-token", "refresh_token": "test-refresh-token",
                "expires_in": 3600, "token_type": "Bearer", "scope": " ".join(SCOPES)}
    cfg = client_config()
    out = _http_post_json(TOKEN_URL, {
        "code": code, "client_id": cfg["client_id"], "client_secret": cfg["client_secret"],
        "redirect_uri": cfg["redirect_uri"], "grant_type": "authorization_code"})
    if "access_token" not in out:
        raise RuntimeError(f"Token exchange failed: {out}")
    return out


def refresh_access_token(refresh_token: str) -> dict:
    if _test_mode():
        return {"access_token": "test-access-token-refreshed", "expires_in": 3600,
                "token_type": "Bearer"}
    cfg = client_config()
    out = _http_post_json(TOKEN_URL, {
        "refresh_token": refresh_token, "client_id": cfg["client_id"],
        "client_secret": cfg["client_secret"], "grant_type": "refresh_token"})
    if "access_token" not in out:
        raise RuntimeError(f"Token refresh failed: {out}")
    return out


def revoke_token(token: str) -> None:
    if _test_mode():
        return
    try:
        _http_post_json(REVOKE_URL, {"token": token})
    except Exception:
        pass  # revocation is best-effort; the stored blob is deleted anyway


def get_profile(access_token: str) -> dict:
    if _test_mode():
        return {"emailAddress": DESIGNATED_ACCOUNT, "messagesTotal": 12, "threadsTotal": 8}
    return _http_get_json(PROFILE_URL, access_token)


def tokens_with_expiry(token_response: dict, previous: dict | None = None) -> dict:
    """Normalise a token response for storage. Google only returns a
    refresh token on the first exchange, so keep the previous one on refresh."""
    now = datetime.now()
    return {
        "access_token": token_response["access_token"],
        "refresh_token": token_response.get("refresh_token")
                         or (previous or {}).get("refresh_token"),
        "expires_at": (now + timedelta(seconds=int(token_response.get("expires_in", 3600)))).isoformat(),
        "scope": token_response.get("scope", " ".join(SCOPES)),
        "obtained_at": now.isoformat(),
    }


# ---------------------------------------------------------------- Gmail API
def _valid_access_token(conn, user_id: int) -> tuple[str, dict]:
    """Return (access_token, stored_tokens), refreshing if expired."""
    row = conn.execute(
        "SELECT credential_ref FROM integrations WHERE id='gmail' AND user_id=?",
        (user_id,)).fetchone()
    if not row or not row["credential_ref"]:
        raise RuntimeError("Gmail is not connected.")
    tokens = decrypt_tokens(row["credential_ref"])
    expires = tokens.get("expires_at")
    if expires:
        try:
            if datetime.fromisoformat(expires) > datetime.now() + timedelta(seconds=60):
                return tokens["access_token"], tokens
        except ValueError:
            pass
    if not tokens.get("refresh_token"):
        raise RuntimeError("Gmail access token expired and no refresh token is stored. Reconnect Gmail.")
    refreshed = refresh_access_token(tokens["refresh_token"])
    tokens = tokens_with_expiry(refreshed, tokens)
    conn.execute("UPDATE integrations SET credential_ref=? WHERE id='gmail' AND user_id=?",
                 (encrypt_tokens(tokens), user_id))
    conn.commit()
    return tokens["access_token"], tokens


def list_inbox(conn, user_id: int, max_results: int = 10) -> list[dict]:
    """Read-only inbox list. Returns messages with id, subject, from, date,
    snippet. Updates last_sync on success, last_error on failure."""
    if _test_mode():
        _mark_sync(conn, user_id, ok=True)
        return [
            {"id": "test-msg-1", "threadId": "test-thread-1",
             "from": "Marcus Bennett <marcus@example.com>", "subject": "Re: my house on River Rd",
             "date": "2026-11-30", "snippet": "Thanks for following up, I would like to talk this week."},
            {"id": "test-msg-2", "threadId": "test-thread-2",
             "from": "Denise Carter <denise@example.com>", "subject": "Selling my rental",
             "date": "2026-11-29", "snippet": "Can you share what a cash offer could look like?"},
        ]
    token, _ = _valid_access_token(conn, user_id)
    try:
        listing = _http_get_json(f"{GMAIL_API}/messages?maxResults={max_results}", token)
        out = []
        for m in (listing.get("messages") or [])[:max_results]:
            detail = _http_get_json(
                f"{GMAIL_API}/messages/{m['id']}?format=metadata&metadataHeaders=From&metadataHeaders=Subject&metadataHeaders=Date",
                token)
            headers = {h["name"].lower(): h["value"] for h in detail.get("payload", {}).get("headers", [])}
            out.append({"id": detail.get("id"), "threadId": detail.get("threadId"),
                        "from": headers.get("from", ""), "subject": headers.get("subject", ""),
                        "date": headers.get("date", ""), "snippet": detail.get("snippet", "")})
        _mark_sync(conn, user_id, ok=True)
        return out
    except Exception as e:
        _mark_sync(conn, user_id, ok=False, error=str(e))
        raise


def build_rfc822(from_addr: str, to: str, subject: str, body: str) -> str:
    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    return base64.urlsafe_b64encode(msg.as_bytes()).decode()


def send_email(conn, user_id: int, to: str, subject: str, body: str) -> dict:
    """Send one email via Gmail. Returns Google's response (message id).
    Raises RuntimeError with Google's error on failure; callers must
    record that as failed, never as sent."""
    if not to or "@" not in to:
        raise ValueError("A valid recipient email address is required to send via Gmail.")
    if _test_mode():
        _mark_sync(conn, user_id, ok=True)
        return {"id": "test-message-1", "threadId": "test-thread-1",
                "labelIds": ["SENT"]}
    token, _ = _valid_access_token(conn, user_id)
    account = _account(conn, user_id) or DESIGNATED_ACCOUNT
    raw = build_rfc822(account, to, subject, body)
    try:
        out = _http_post_gmail(f"{GMAIL_API}/messages/send", token, {"raw": raw})
        _mark_sync(conn, user_id, ok=True)
        return out
    except Exception as e:
        _mark_sync(conn, user_id, ok=False, error=str(e))
        raise


def create_calendar_event(conn, user_id: int, summary: str, start_iso: str,
                          end_iso: str, description: str = "",
                          attendee_email: str | None = None) -> dict:
    """Create a Google Calendar event with the stored Gmail OAuth tokens.
    Returns {"event_id": str}. In test mode (WAP_GMAIL_TEST_TRANSPORT=1
    or WAP_CALENDAR_TEST_TRANSPORT=1) returns a canned test event id
    with no network call. Raises RuntimeError when Gmail is not
    connected or Google rejects the event; callers must record that
    as not synced, never as synced."""
    if os.environ.get("WAP_CALENDAR_TEST_TRANSPORT") == "1" or _test_mode():
        return {"event_id": "test-event-000000000000000000000001",
                "test_mode": True, "html_link": "https://example.invalid/calendar/test-event-1"}
    token, _ = _valid_access_token(conn, user_id)
    payload = {"summary": summary, "description": description,
               "start": {"dateTime": start_iso}, "end": {"dateTime": end_iso}}
    if attendee_email:
        payload["attendees"] = [{"email": attendee_email}]
    out = _http_post_gmail(CALENDAR_API, token, payload)
    if "id" not in out:
        raise RuntimeError(f"Google Calendar did not return an event id: {str(out)[:300]}")
    return {"event_id": out["id"], "html_link": out.get("htmlLink")}


def _account(conn, user_id: int) -> str | None:
    row = conn.execute("SELECT account FROM integrations WHERE id='gmail' AND user_id=?",
                       (user_id,)).fetchone()
    return row["account"] if row else None


def _mark_sync(conn, user_id: int, ok: bool, error: str | None = None) -> None:
    now = datetime.now().isoformat()
    if ok:
        conn.execute("UPDATE integrations SET last_sync=?, last_error=NULL WHERE id='gmail' AND user_id=?",
                     (now, user_id))
    else:
        conn.execute("UPDATE integrations SET last_error=? WHERE id='gmail' AND user_id=?",
                     (error or "unknown error", user_id))
    conn.commit()
