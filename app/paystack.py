"""Real Paystack subscription connector for Wholesale AI Partners.

Price, fixed by the owner (2026-11-30, rebranding PR #2):
  USD $27.00 per month = 2700 cents, currency "USD".
  This is NOT NGN 27,000 and NOT NGN 2,700,000. Paystack's API takes the
  amount in the smallest unit of the currency, so USD $27.00 is 2700.
  Paystack's Plan API supports NGN / GHS / ZAR / USD; this product charges
  USD only. WAP_PAYSTACK_CURRENCY must be "USD" and
  WAP_PAYSTACK_AMOUNT_MINOR must be 2700, or the connector refuses to
  configure. USD charging / settlement must also be enabled on the
  Paystack account in the Paystack dashboard; the app cannot enable that
  for you, and setup-info says so explicitly.

Flow (server decides everything; the frontend never decides a price):
  1. POST /api/subscription/paystack/initialize (auth) creates a Paystack
     transaction for USD 2700 and returns only the authorization_url and
     the reference. It never grants Pro.
  2. The user pays on Paystack's checkout page. Paystack redirects to
     GET /api/subscription/paystack/callback?reference=..., which verifies
     the transaction with Paystack's API and only then activates Pro,
     after checking status == "success", amount == 2700 and
     currency == "USD" and the customer email matches the account.
  3. Paystack also sends webhooks to POST /api/subscription/paystack/webhook.
     The signature is verified first (401 if invalid). charge.success is
     re-verified with the API before any plan change, and processing is
     idempotent by payment reference (UNIQUE), so a duplicate delivery
     never creates a second payment or a second activation.

Credentials: server environment variables only, never in frontend code,
never in chat, never in the repo:
  WAP_PAYSTACK_SECRET_KEY   Paystack secret key (sk_test_... / sk_live_...)
  WAP_PAYSTACK_PLAN_CODE    Paystack plan code, e.g. PLN_... (optional;
                            without it, a one-off USD 2700 transaction is
                            created and no subscription is started)
  WAP_PAYSTACK_CURRENCY     must be "USD" (default "USD")
  WAP_PAYSTACK_AMOUNT_MINOR must be 2700 (default 2700)
  WAP_PAYSTACK_WEBHOOK_SECRET  webhook secret, whsec_... (new
                            Paystack-Signature) or the secret key for the
                            deprecated x-paystack-signature
  WAP_PUBLIC_URL            public base URL, e.g. https://your-app.onrender.com
                            (callback and webhook URLs are built from it)

Test transport: when WAP_ALLOW_TEST_ACTIVATE=1 AND
WAP_PAYSTACK_TEST_TRANSPORT=1, Paystack API calls are replaced by a
clearly labelled in-process fake returning canned responses. This exists
only so the test suite can exercise the flow end to end without a real
Paystack account or a real payment; it is never a claim of a real
payment. Webhook signature verification is NOT faked: it always uses
the real HMAC check, so a bad signature is still rejected in tests.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

API_BASE = "https://api.paystack.co"

# Fixed product price. Do not change without the owner's explicit approval.
AMOUNT_MINOR = 2700          # USD $27.00 in cents
CURRENCY = "USD"
PRICE_USD = 27
PLAN_NAME = "Wholesale AI Partners Pro"
WEBHOOK_TOLERANCE_SECONDS = 300

# In test-transport mode only: reference -> customer email, so the canned
# verify response can return the right customer for a reference created
# by the canned initialize call. Never used in production.
_TEST_REFS: dict[str, str] = {}


def _test_mode() -> bool:
    return (os.environ.get("WAP_ALLOW_TEST_ACTIVATE") == "1"
            and os.environ.get("WAP_PAYSTACK_TEST_TRANSPORT") == "1")


def config() -> dict:
    """Paystack config from server env only. Amount / currency are fixed."""
    return {
        "secret_key": os.environ.get("WAP_PAYSTACK_SECRET_KEY") or None,
        "plan_code": os.environ.get("WAP_PAYSTACK_PLAN_CODE") or None,
        "currency": os.environ.get("WAP_PAYSTACK_CURRENCY") or CURRENCY,
        "amount_minor": int(os.environ.get("WAP_PAYSTACK_AMOUNT_MINOR") or AMOUNT_MINOR),
        "webhook_secret": os.environ.get("WAP_PAYSTACK_WEBHOOK_SECRET") or None,
        "public_url": (os.environ.get("WAP_PUBLIC_URL") or "").rstrip("/"),
    }


def config_error() -> str | None:
    """Return a human-readable config problem, or None if configured."""
    cfg = config()
    if not cfg["secret_key"]:
        return "WAP_PAYSTACK_SECRET_KEY is not set on the server."
    if cfg["currency"] != CURRENCY:
        return (f"WAP_PAYSTACK_CURRENCY is {cfg['currency']!r}; this product "
                f"charges USD only (currency must be {CURRENCY!r}).")
    if cfg["amount_minor"] != AMOUNT_MINOR:
        return (f"WAP_PAYSTACK_AMOUNT_MINOR is {cfg['amount_minor']}; this "
                f"product is USD {PRICE_USD} = {AMOUNT_MINOR} cents.")
    return None


def is_configured() -> bool:
    return config_error() is None


def setup_steps(public_url: str | None = None) -> str:
    base = public_url or config()["public_url"] or "https://<your-app-url>"
    return (
        "1. In the Paystack dashboard (dashboard.paystack.com), create a plan: "
        f"name '{PLAN_NAME}', amount 2700, currency USD, interval monthly. "
        "Copy its plan code (PLN_...). "
        "2. In the Paystack dashboard, confirm USD charging and USD settlement "
        "are enabled on the account; if USD is not enabled, Paystack will "
        "reject USD transactions and this product cannot charge $27. "
        "3. In the Paystack dashboard, Settings > API Keys & Webhooks, copy "
        "the secret key (sk_test_... for testing, sk_live_... for real payments) "
        f"and set the webhook URL to {base}/api/subscription/paystack/webhook. "
        "Copy the webhook secret (whsec_...). "
        "4. Set server environment variables WAP_PAYSTACK_SECRET_KEY, "
        "WAP_PAYSTACK_PLAN_CODE, WAP_PAYSTACK_WEBHOOK_SECRET and "
        f"WAP_PUBLIC_URL={base} (never in chat, never in the repo, never in "
        "frontend code), restart the server, then use the Upgrade page. "
        "5. Do a real test payment with a test card first (Paystack test mode), "
        "check the subscription status, then switch to the live key."
    )


# ---------------------------------------------------------------- HTTP helpers
def _http_json(method: str, path: str, payload: dict | None = None) -> dict:
    cfg = config()
    url = API_BASE + path
    body = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=body, method=method, headers={
        "Authorization": f"Bearer {cfg['secret_key']}",
        "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")[:500]
        raise RuntimeError(f"Paystack returned {e.code}: {raw}") from e


# ---------------------------------------------------------------- transactions
def initialize_transaction(email: str, reference: str, callback_url: str) -> dict:
    """Create a Paystack transaction for the fixed USD 2700 price.
    Returns the raw Paystack response. Never grants access."""
    if _test_mode():
        _TEST_REFS[reference] = email
        return {"status": True, "message": "Authorization URL created (TEST TRANSPORT)",
                "data": {"authorization_url": "https://checkout.paystack.com/test-wap",
                         "access_code": "test-access-code", "reference": reference}}
    payload = {"email": email, "amount": AMOUNT_MINOR, "currency": CURRENCY,
               "reference": reference, "callback_url": callback_url}
    if config()["plan_code"]:
        payload["plan"] = config()["plan_code"]
    return _http_json("POST", "/transaction/initialize", payload)


def verify_transaction(reference: str) -> dict:
    """Verify a transaction with Paystack. Returns the raw response."""
    if _test_mode():
        email = _TEST_REFS.get(reference, "")
        if reference.endswith("-wrongamount"):
            data = {"status": "success", "reference": reference, "amount": 1000,
                    "currency": "USD", "customer": {"email": email}}
        elif reference.endswith("-wrongcurrency"):
            data = {"status": "success", "reference": reference, "amount": AMOUNT_MINOR,
                    "currency": "NGN", "customer": {"email": email}}
        else:
            data = {"status": "success", "reference": reference, "amount": AMOUNT_MINOR,
                    "currency": CURRENCY, "customer": {"email": email},
                    "authorization": {"authorization_code": "AUTH_test",
                                      "channel": "card", "last4": "4242"},
                    # Test transport only: derive a unique subscription code per
                    # reference, like real Paystack (one code per subscription).
                    # A shared code would let one user's activation overwrite
                    # another user's subscription row.
                    "subscription": {"subscription_code": "SUB_test_" + reference.replace("wap-", "").replace("-", "")[:16],
                                     "status": "active",
                                     "email_token": "test-email-token"}}
        return {"status": True, "message": "Verification successful (TEST TRANSPORT)",
                "data": data}
    return _http_json("GET", f"/transaction/verify/{urllib.parse.quote(reference, safe='')}")


def fetch_subscription(code: str) -> dict:
    """Fetch a subscription from Paystack (GET /subscription/{code}).
    Used to verify a subscription.create webhook before granting Pro."""
    if _test_mode():
        # Test-only markers: a code ending in -wrongplan fetches a wrong-amount
        # subscription, so tests can prove subscription.create does not grant
        # Pro on a wrong-plan webhook. A code ending in -wrongcustomer
        # fetches a subscription owned by a different customer, so tests
        # can prove it does not grant Pro to the wrong user.
        amt = 1000 if code.endswith("-wrongplan") else AMOUNT_MINOR
        cust_email = "someone-else@example.com" if code.endswith("-wrongcustomer") else ""
        return {"status": True, "message": "Subscription fetched (TEST TRANSPORT)",
                "data": {"subscription_code": code, "status": "active",
                         "amount": amt, "currency": CURRENCY,
                         "customer": {"email": cust_email} if cust_email else {},
                         "plan": {"plan_code": config()["plan_code"]},
                         "email_token": "test-email-token",
                         "next_payment_date": "2026-12-30T00:00:00"}}
    return _http_json("GET", f"/subscription/{urllib.parse.quote(code, safe='')}")


def disable_subscription(code: str, token: str) -> dict:
    """Disable a Paystack subscription. `token` MUST be the subscription's
    email_token (from the subscription object / webhook), NOT the card
    authorization code. Paystack rejects disable calls with the wrong token."""
    if _test_mode():
        return {"status": True, "message": "Subscription disabled (TEST TRANSPORT)"}
    return _http_json("POST", "/subscription/disable", {"code": code, "token": token})


# ---------------------------------------------------------------- webhooks
def verify_webhook(raw_body: bytes, headers) -> bool:
    """Verify a Paystack webhook signature. Supports both formats:
    - new Paystack-Signature: "t=<timestamp>,v1=<hex>" where v1 is
      HMAC-SHA512(webhook_secret, "<timestamp>.<raw body>"), 300s tolerance
    - deprecated x-paystack-signature: HMAC-SHA512(secret key, raw body)
    Returns False (not an exception) on any failure, so callers return 401.
    The webhook secret is never faked in test mode."""
    cfg = config()
    secret = (cfg["webhook_secret"] or "").encode()
    if not secret:
        return False
    get = headers.get if hasattr(headers, "get") else lambda k, d=None: None
    new_sig = get("Paystack-Signature") or get("paystack-signature")
    if new_sig:
        # Paystack may send several v1 values (key rotation); accept any match.
        ts = None
        v1s = []
        for part in new_sig.split(","):
            if "=" not in part:
                continue
            k, v = part.split("=", 1)
            if k.strip() == "t":
                try:
                    ts = int(v.strip())
                except ValueError:
                    return False
            elif k.strip() == "v1":
                v1s.append(v.strip())
        if ts is None or not v1s:
            return False
        if abs(time.time() - ts) > WEBHOOK_TOLERANCE_SECONDS:
            return False
        expected = hmac.new(secret, f"{ts}.".encode() + raw_body,
                            hashlib.sha512).hexdigest()
        return any(hmac.compare_digest(expected, v1) for v1 in v1s)
    old_sig = get("X-Paystack-Signature") or get("x-paystack-signature")
    if old_sig:
        expected = hmac.new(secret, raw_body, hashlib.sha512).hexdigest()
        return hmac.compare_digest(expected, old_sig)
    return False


def sign_test_webhook(raw_body: bytes, secret: str, ts: int | None = None) -> str:
    """Helper for the test suite: build a valid new-format signature."""
    ts = ts if ts is not None else int(time.time())
    v1 = hmac.new(secret.encode(), f"{ts}.".encode() + raw_body,
                  hashlib.sha512).hexdigest()
    return f"t={ts},v1={v1}"
