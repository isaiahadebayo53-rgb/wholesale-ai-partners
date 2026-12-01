"""AI provider interface for Wholesale AI Partners (v2.7.0).

Provider-agnostic. The built-in rule-based provider is always the
fallback. A live provider is used ONLY when it is configured with
server environment variables:

  WAP_AI_PROVIDER=<provider>   "openai" | "anthropic" | "claude" | "gemini"
                               | an OpenAI-compatible provider name
  WAP_AI_API_KEY=<key>         server env only, never in code, never in
                               the frontend, never pasted in chat
  WAP_AI_MODEL=<model>         optional, provider default otherwise
  WAP_AI_BASE_URL=<url>        optional, for an OpenAI-compatible endpoint

Supported live providers (stdlib urllib only, no new dependency):
  * openai:    POST https://api.openai.com/v1/chat/completions
  * anthropic / claude: POST https://api.anthropic.com/v1/messages
  * gemini:    POST https://generativelanguage.googleapis.com/v1beta/
               models/{model}:generateContent?key=...
  * any other provider name with WAP_AI_BASE_URL set: treated as an
    OpenAI-compatible chat-completions endpoint.

Test transport: WAP_AI_TEST_TRANSPORT=1 (or WAP_LIVE_TEST_TRANSPORT=1)
returns a clearly labelled canned reply with no network call, so the
test suite can exercise the live path without a real key. Test mode is
never a claim of a real AI reply.

Safety: the key is never logged, never returned by any API, and never
stored. A live reply is always checked against the rule-based agent's
own guardrails in the caller (main.py): a live provider that returns
an empty reply, or a reply that pastes a key, falls back to the
built-in agent. A provider error never breaks chat: it falls back
to the built-in agent and the error is reported in the response as
live_ai_error, never hidden. Since v2.7.0 the caller also passes the
user's real data (real leads only, never samples) in context["data"],
and the system prompt tells the model to use only those facts.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Protocol

SUPPORTED_PROVIDERS = ("openai", "anthropic", "claude", "gemini")
DEFAULT_MODELS = {"openai": "gpt-4o-mini", "anthropic": "claude-3-5-sonnet-latest",
                  "claude": "claude-3-5-sonnet-latest", "gemini": "gemini-2.0-flash"}


class AIProvider(Protocol):
    name: str

    def generate(self, *, user_text: str, context: dict) -> dict:
        """Return {"reply": str, "actions": list, "citations": list}."""
        ...


class BuiltinProvider:
    """Deterministic rule-based agent. Scores in code, searches the KB
    by keyword, drafts from templates. Never invents facts."""

    name = "builtin"

    def __init__(self, engine):
        # engine is a callable(user_text, context) -> dict, supplied by
        # the app so the rule logic stays in one place (app/main.py).
        self._engine = engine

    def generate(self, *, user_text: str, context: dict) -> dict:
        return self._engine(user_text, context)


def ai_config() -> dict:
    provider = os.environ.get("WAP_AI_PROVIDER", "").strip().lower()
    return {
        "provider": provider or None,
        "model": os.environ.get("WAP_AI_MODEL") or DEFAULT_MODELS.get(provider, "gpt-4o-mini"),
        "base_url": os.environ.get("WAP_AI_BASE_URL") or None,
        "key_set": bool(os.environ.get("WAP_AI_API_KEY")),
        "test_mode": os.environ.get("WAP_AI_TEST_TRANSPORT") == "1"
                     or os.environ.get("WAP_LIVE_TEST_TRANSPORT") == "1",
    }


def is_live_configured() -> bool:
    cfg = ai_config()
    if cfg["test_mode"]:
        return True
    if not cfg["provider"] or not cfg["key_set"]:
        return False
    return cfg["provider"] in SUPPORTED_PROVIDERS or bool(cfg["base_url"])


def _post_json(url: str, payload: dict, headers: dict) -> dict:
    body = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")[:500]
        raise RuntimeError(f"AI provider returned {e.code}: {raw}") from e


def _system_prompt(context: dict) -> str:
    base = ("You are the Wholesale AI Partners assistant for a US real "
            "estate wholesaler. Answer in plain, practical language. "
            "Qualify sellers on budget, authority, need and timeline. "
            "Never invent a lead, a price, a comp, a client or a result. "
            "If you do not know something, say so. Keep replies short.")
    data = (context or {}).get("data")
    if not data:
        return base
    # The caller's real, user-owned facts. Sample leads are already
    # excluded by the caller. The model may only use what is listed
    # here; anything not listed it must say it does not have.
    lines = ["\n\nThe user's real data right now (use only these facts, never invent others):",
             f"- Real leads: {data.get('real_lead_count', 0)}"
             f" (sample leads excluded: {data.get('sample_leads_excluded', 0)})."]
    for h in data.get("hot_leads") or []:
        lines.append(f"- Hot lead: {h.get('name')} ({h.get('score')}/100), "
                     f"{h.get('property')}, {h.get('city')}. {h.get('motivation') or ''}")
    for a in data.get("appointments_next_24h") or []:
        lines.append(f"- Appointment in the next 24 hours: {a.get('lead_name')} at {a.get('start')}.")
    for f in data.get("overdue_followups") or []:
        lines.append(f"- Overdue follow-up: Day {f.get('day')} for {f.get('lead_name')}.")
    lines.append(f"- Plan: {data.get('plan')}.")
    lines.append("If the user asks about a lead, appointment, price, or result "
                 "that is not listed above, say you do not have that record and "
                 "ask them to add it. Never name a lead that is not listed above.")
    return base + "\n".join(lines)


class LiveProvider:
    """A configured live AI provider. One instance per chat call; the
    API key is read from the environment at call time and never stored."""

    name = "live"

    def __init__(self, provider: str | None = None, model: str | None = None):
        cfg = ai_config()
        self.provider = (provider or cfg["provider"] or "openai").lower()
        self.model = model or cfg["model"]
        self.base_url = cfg["base_url"]
        self.test_mode = cfg["test_mode"]

    def generate(self, *, user_text: str, context: dict) -> dict:
        if self.test_mode:
            return {"reply": ("[Test AI reply] I understood your message and would "
                              "answer it with a live AI model once a real provider key "
                              "is set. This is a test reply only, not a real AI answer."),
                    "actions": [], "citations": [], "test_mode": True}
        key = os.environ.get("WAP_AI_API_KEY") or ""
        if not key:
            raise RuntimeError("Live AI provider is not configured: WAP_AI_API_KEY is not set.")
        system = _system_prompt(context)
        if self.provider in ("anthropic", "claude"):
            out = _post_json("https://api.anthropic.com/v1/messages",
                             {"model": self.model, "max_tokens": 1024,
                              "system": system,
                              "messages": [{"role": "user", "content": user_text}]},
                             {"x-api-key": key, "anthropic-version": "2023-06-01"})
            parts = out.get("content") or []
            text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        elif self.provider == "gemini":
            url = ("https://generativelanguage.googleapis.com/v1beta/models/"
                   f"{urllib.parse.quote(self.model)}:generateContent?key={urllib.parse.quote(key)}")
            out = _post_json(url, {"contents": [{"parts": [{"text": system + "\n\n" + user_text}]}]}, {})
            cands = out.get("candidates") or []
            text = ""
            if cands:
                parts = (cands[0].get("content") or {}).get("parts") or []
                text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        else:
            # openai, or any OpenAI-compatible provider via WAP_AI_BASE_URL
            base = (self.base_url or "https://api.openai.com/v1").rstrip("/")
            out = _post_json(base + "/chat/completions",
                             {"model": self.model,
                              "messages": [{"role": "system", "content": system},
                                           {"role": "user", "content": user_text}]},
                             {"Authorization": f"Bearer {key}"})
            choices = out.get("choices") or []
            text = ""
            if choices:
                text = ((choices[0].get("message") or {}).get("content") or "")
        if not text.strip():
            raise RuntimeError("Live AI provider returned an empty reply.")
        return {"reply": text.strip(), "actions": [], "citations": []}


def get_live_provider() -> LiveProvider | None:
    """Return a live provider when one is configured (or in test mode),
    otherwise None. The caller falls back to BuiltinProvider."""
    return LiveProvider() if is_live_configured() else None


def ai_status() -> dict:
    cfg = ai_config()
    configured = is_live_configured()
    if cfg["test_mode"]:
        return {"provider": cfg["provider"] or "openai", "label": "Live AI (test mode)",
                "live_ai": True, "test_mode": True,
                "live_provider_requested": cfg["provider"] or None,
                "live_provider_configured": True,
                "note": ("Test transport only. No real AI call is made and no key is "
                         "used. Set a real WAP_AI_PROVIDER and WAP_AI_API_KEY on the "
                         "server to use a live provider.")}
    if not cfg["provider"]:
        return {"provider": "builtin", "label": "Built-in agent", "live_ai": False,
                "live_provider_requested": None, "live_provider_configured": False,
                "note": ("No live AI service is connected. Replies come from the built-in "
                         "rule-based agent. To connect a live provider, set WAP_AI_PROVIDER "
                         "and WAP_AI_API_KEY as server environment variables. Do not paste keys in chat.")}
    if not cfg["key_set"]:
        return {"provider": "builtin", "label": "Built-in agent", "live_ai": False,
                "live_provider_requested": cfg["provider"], "live_provider_configured": False,
                "note": (f"A live provider ({cfg['provider']}) is requested but no API key "
                         "is set on the server, so the built-in agent is still answering.")}
    if cfg["provider"] not in SUPPORTED_PROVIDERS and not cfg["base_url"]:
        return {"provider": "builtin", "label": "Built-in agent", "live_ai": False,
                "live_provider_requested": cfg["provider"], "live_provider_configured": False,
                "note": (f"Provider '{cfg['provider']}' is not supported. Use openai, "
                         "anthropic, gemini, or set WAP_AI_BASE_URL for an OpenAI-compatible "
                         "endpoint. The built-in agent is still answering.")}
    return {"provider": cfg["provider"], "label": f"Live AI ({cfg['provider']})",
            "live_ai": True, "model": cfg["model"],
            "live_provider_requested": cfg["provider"], "live_provider_configured": True,
            "note": ("Live AI is configured. Replies come from the provider; if the "
                     "provider fails, chat falls back to the built-in agent and reports it.")}
