"""Integration framework for Wholesale AI Partners.

The 24-connector catalog from the master prompt. Every connector is
honestly "not_connected" until a real OAuth / API-key connection is
implemented and tested for that provider. Connecting is NOT simulated:
POST /api/integrations/{id}/connect returns 501 with the exact setup
each provider needs. Credentials are never stored in frontend code and
never pasted in chat; when a connector is implemented, its tokens live
in the server-side integrations table as a secure reference only.

Priority order for real implementation: Gmail, Google Calendar,
WhatsApp, Paystack, Twilio SMS, then the other CRM / communication
connectors.
"""
from __future__ import annotations

# (id, name, purpose, auth, scopes, setup_needed, notes)
CONNECTORS = [
    ("gmail", "Gmail", "Read and send seller email", "oauth",
     ["https://www.googleapis.com/auth/gmail.readonly",
      "https://www.googleapis.com/auth/gmail.send",
      "https://www.googleapis.com/auth/calendar.readonly"],
     "Google Cloud project with Gmail API (and Calendar API) enabled, OAuth client ID "
     "and secret as server env vars WAP_GOOGLE_CLIENT_ID / WAP_GOOGLE_CLIENT_SECRET, "
     "redirect URI http://127.0.0.1:8000/api/integrations/gmail/callback, "
     "then sign in with isaiahadebayo53@gmail.com. See app/gmail.py for the exact steps.",
     "Designated account: isaiahadebayo53@gmail.com."),
    ("google_calendar", "Google Calendar", "Check when you are free and book seller calls", "oauth",
     ["calendar.freebusy", "calendar.events"],
     "Google Cloud project with Calendar API enabled and an OAuth client, "
     "same project as Gmail. Implemented in code (v2.6.0): appointments sync "
     "to Google Calendar with the Gmail OAuth tokens; the consent now "
     "requests calendar.events, so a pre-v2.6.0 Gmail connection must reconnect.",
     None),
    ("whatsapp", "WhatsApp Business", "Message sellers on WhatsApp", "oauth",
     ["whatsapp_business_messaging", "whatsapp_business_management"],
     "Meta Business account, WhatsApp Business app, phone number ID, "
     "and a permanent access token from Meta. Implemented in code (v2.6.0): "
     "POST /api/messaging/whatsapp, env WHATSAPP_TOKEN / WHATSAPP_PHONE_NUMBER_ID.",
     None),
    ("facebook", "Facebook", "Post and reply on your Page", "oauth",
     ["pages_show_list", "pages_manage_posts", "pages_manage_engagement"],
     "Meta app with Facebook Login and Pages permissions, plus App Review "
     "for the pages permissions.",
     None),
    ("messenger", "Messenger", "Reply to seller messages on Messenger", "oauth",
     ["pages_messaging"],
     "Meta app with Messenger permissions and a connected Facebook Page.",
     None),
    ("instagram", "Instagram", "Reply to DMs and comments", "oauth",
     ["instagram_business_basic", "instagram_business_manage_messages"],
     "Meta app, Instagram Business account linked to a Facebook Page, "
     "and App Review.",
     "Auto-messaging needs official API verification."),
    ("linkedin", "LinkedIn", "Post and share", "oauth",
     ["openid", "profile", "w_member_social"],
     "LinkedIn developer app with Sign In with LinkedIn and Share on LinkedIn.",
     "Draft plus human send only. No cold outreach via the official API."),
    ("ghl", "GoHighLevel", "Sync leads to your CRM", "api_key",
     ["crm.read", "crm.write"],
     "GoHighLevel sub-account API key (server side only).",
     None),
    ("hubspot", "HubSpot", "Sync leads to HubSpot CRM", "oauth",
     ["crm.objects.contacts.read", "crm.objects.contacts.write"],
     "HubSpot private app or OAuth app with contacts scopes.",
     None),
    ("salesforce", "Salesforce", "Sync leads to Salesforce", "oauth",
     ["api", "refresh_token"],
     "Salesforce connected app with OAuth.",
     None),
    ("zoho", "Zoho CRM", "Sync leads to Zoho CRM", "oauth",
     ["ZohoCRM.modules.leads.ALL"],
     "Zoho API console client with CRM scopes.",
     None),
    ("pipedrive", "Pipedrive", "Sync leads to Pipedrive", "oauth",
     ["deals:full", "persons:full"],
     "Pipedrive app with OAuth.",
     None),
    ("slack", "Slack", "Team notifications about hot leads", "oauth",
     ["chat:write", "channels:read"],
     "Slack app with bot token and channel access.",
     None),
    ("zoom", "Zoom", "Seller video calls", "oauth",
     ["meeting:write", "user:read"],
     "Zoom Server-to-Server OAuth app.",
     None),
    ("calendly", "Calendly", "Book seller calls", "oauth",
     ["users:read", "scheduled_events:read", "scheduled_events:write"],
     "Calendly OAuth app.",
     None),
    ("stripe", "Stripe", "Take $27/month payments", "api_key",
     ["payments.read", "payments.write"],
     "Stripe account and restricted API key (server side only). "
     "Stripe does not support Nigerian businesses directly; use Paystack "
     "unless a supported entity exists.",
     None),
    ("paystack", "Paystack", "Take $27/month payments", "api_key",
     ["payments.read", "payments.write"],
     "Paystack account, secret key and a $27/month plan created in the "
     "Paystack dashboard (server side only). This is the intended live provider.",
     None),
    ("flutterwave", "Flutterwave", "Take payments", "api_key",
     ["payments.read", "payments.write"],
     "Flutterwave account and secret key (server side only).",
     None),
    ("twilio", "Twilio", "Send SMS", "api_key",
     ["sms.send"],
     "Twilio account SID, auth token and a sender number (server side only). "
     "Implemented in code (v2.6.0): POST /api/messaging/sms and missed-call "
     "text-back, env TWILIO_SID / TWILIO_TOKEN / TWILIO_NUMBER.",
     None),
    ("sendgrid", "SendGrid", "Send email", "api_key",
     ["mail.send"],
     "SendGrid API key and a verified sender (server side only).",
     None),
    ("zapier", "Zapier", "Connect 5,000+ apps", "oauth",
     ["zapier.connect"],
     "Zapier integration / webhook URL.",
     None),
    ("make", "Make", "Automations and workflows", "api_key",
     ["workflows.execute"],
     "Make API token and scenario webhook (server side only).",
     None),
    ("zillow", "Zillow / property data", "Property values and comps", "api_key",
     ["property.read"],
     "Zillow Bridge API access (approval required). Implemented in code (v2.6.0) "
     "as a provider interface only: env WAP_PROPERTY_PROVIDER / WAP_PROPERTY_API_KEY / "
     "WAP_PROPERTY_BASE_URL; without a provider, estimates are estimate-only and no comps are invented.",
     None),
    ("realtor", "Realtor / property data", "Property listings and values", "api_key",
     ["property.read"],
     "Realtor / RapidAPI key (server side only). Implemented in code (v2.6.0) "
     "as a provider interface only, same env as Zillow above; without a provider, no comps are invented.",
     None),
]


def catalog():
    return [
        {
            "id": cid, "name": name, "purpose": purpose, "auth": auth,
            "scopes": scopes, "status": "not_connected",
            "setup_needed": setup, "limited_note": note,
        }
        for cid, name, purpose, auth, scopes, setup, note in CONNECTORS
    ]


def find(cid: str):
    for row in CONNECTORS:
        if row[0] == cid:
            return row
    return None
