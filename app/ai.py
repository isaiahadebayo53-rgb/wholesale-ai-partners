"""AI provider interface for Wholesale AI Partners.

Provider-agnostic backend interface. Only the built-in rule-based provider
is registered in this build. A live provider is NOT connected, and no
external AI API is called. To add one later, implement AIProvider and
register it in get_provider() behind explicit configuration:

  WAP_AI_PROVIDER=<provider name>   e.g. "openai", "claude", "gemini"
  WAP_AI_API_KEY=<key>              set as an environment variable on the
                                    server only, never in code, never in
                                    the frontend, never pasted in chat.
  WAP_AI_MODEL=<model name>

Until those are set and a provider implementation exists, /api/ai/status
reports provider="builtin", live_ai=false, and every reply is labelled
"Built-in agent". The rule-based provider is the fallback in all cases.
"""
from __future__ import annotations

import os
from typing import Protocol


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


def ai_status() -> dict:
    provider = os.environ.get("WAP_AI_PROVIDER", "").strip().lower()
    configured = bool(provider and os.environ.get("WAP_AI_API_KEY"))
    return {
        "provider": "builtin",
        "label": "Built-in agent",
        "live_ai": False,
        "live_provider_requested": provider or None,
        "live_provider_configured": configured,
        "note": (
            "No live AI service is connected. Replies come from the built-in "
            "rule-based agent. To connect a live provider, set WAP_AI_PROVIDER "
            "and WAP_AI_API_KEY as server environment variables and register "
            "a provider implementation in app/ai.py. Do not paste keys in chat."
            if not configured
            else (
                f"A live provider ({provider}) is requested and a key is set, "
                "but no provider implementation is registered in this build, "
                "so the built-in agent is still answering."
            )
        ),
    }
