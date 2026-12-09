"""
Zero Revolver — wrapper around REVOLVER-SYSTEM's AsyncRevolver.

Provides the same interface as the old cascading Revolver:
- generate(prompt, system_prompt) -> str
- last_used_provider attribute for status reporting

Uses REVOLVER-SYSTEM's advanced features:
- Staggered hedged racing
- Adaptive health scoring & circuit breakers
- Judge for auto-repair
- Universal provider detection (Gemini, Groq, OpenRouter, etc.)
"""

import os
import logging
from typing import Optional, Any

from revolver import AsyncRevolver, detect_provider

logger = logging.getLogger(__name__)


# OpenRouter API key - set via environment variable OPENROUTER_KEY
# Default is empty; the key should be provided via environment at runtime
OPENROUTER_KEY = os.environ.get("OPENROUTER_KEY", "")

# Curated model lists - verified working models
OPENROUTER_MODELS = [
    # Free tier models (good for budget)
    "meta/muse-ember-1.1:free",
    "recursive/flint-v1.1:free",
    "scaledown/toolcall:free",
    "liquid/lfm-3-1.7b:free",
    "nvidia/nemotron-3.5-super-vl:free",
    # Reliable paid models (fast & capable)
    "google/gemini-4-neon",
    "google/gemini-4-hydrogen",
    "google/gemini-4-carbon",
    "google/gemini-omni-1.2-flash",
    "google/gemini-omni-1.1-flash",
    "anthropic/claude-fable-5.2",
    "anthropic/claude-haiku-5.5",
    "anthropic/claude-sonnet-5.5",
    "meta/muse-ember",
    "openai/gpt-6.2-astra",
    "openai/gpt-6.2-sol",
    "openai/gpt-6.1-terra",
    "openai/gpt-6.1-sol",
]

GEMINI_MODELS = ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-flash"]
GROQ_MODELS = ["llama-3.3-70b-versatile", "openai/gpt-oss-120b", "openai/gpt-oss-20b"]


class ZeroRevolver(AsyncRevolver):
    """AsyncRevolver subclass that tracks the last used chamber."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._last_chamber_name: str = "Unknown"

    async def ask(self, *args, **kwargs) -> Any:
        return await super().ask(*args, **kwargs)

    async def _acall_chamber(self, chamber, messages, timeout=None):
        content, outcome = await super()._acall_chamber(chamber, messages, timeout)
        if content:
            self._last_chamber_name = chamber["name"]
        return content, outcome

    @property
    def last_used_provider(self) -> str:
        return self._last_chamber_name


class Revolver:
    """
    AsyncRevolver wrapper with Zero's provider configuration.

    Priority order:
      1. OpenRouter (multiple models, free + paid) - requires OPENROUTER_KEY env var
      2. Gemini via GEMINI_KEY_1 / GEMINI_KEY_2
      3. Groq via GROQ_KEY

    After every successful call, `last_used_provider` is updated so other parts
    of the bot (e.g. zero status) can report which provider is currently active.
    """

    def __init__(self) -> None:
        self.gemini_key_1: str | None = os.environ.get("GEMINI_KEY_1")
        self.gemini_key_2: str | None = os.environ.get("GEMINI_KEY_2")
        self.groq_key: str | None = os.environ.get("GROQ_KEY")
        self.openrouter_key: str | None = OPENROUTER_KEY
        self._revolver: Optional[ZeroRevolver] = None
        self._initialized: bool = False

    @property
    def last_used_provider(self) -> str:
        if self._revolver:
            return self._revolver.last_used_provider
        return "Unknown"

    async def _ensure_initialized(self) -> None:
        """Lazy-initialize AsyncRevolver with configured providers."""
        if self._initialized:
            return

        self._revolver = ZeroRevolver(
            system_prompt="You are Zero, a helpful Discord bot.",
            timeout=15,
            race_mode="hedged",
            hedge_delay=0.75,
        )

        # Register OpenRouter first (primary provider with many models)
        if self.openrouter_key:
            provider_info = detect_provider(api_key=self.openrouter_key, provider_hint="openrouter")
            for model in OPENROUTER_MODELS:
                tier = "heavy" if any(x in model for x in ["claude", "gpt-6", "gemini-4-", "muse-ember"]) else "sprint"
                self._revolver.add_chamber(
                    name=f"OpenRouter {model}",
                    url=provider_info["chat_url"],
                    api_key=self.openrouter_key,
                    model=model,
                    extra_headers=provider_info["headers"],
                    provider="openrouter",
                    tier=tier,
                )
            logger.info("Registered %d OpenRouter chambers", len(OPENROUTER_MODELS))

        # Register Gemini Key 1
        if self.gemini_key_1:
            provider_info = detect_provider(api_key=self.gemini_key_1, provider_hint="gemini")
            for model in GEMINI_MODELS:
                self._revolver.add_chamber(
                    name=f"Gemini (Key 1) {model}",
                    url=provider_info["chat_url"],
                    api_key=self.gemini_key_1,
                    model=model,
                    extra_headers=provider_info["headers"],
                    provider="gemini",
                    tier="sprint",
                )

        # Register Gemini Key 2
        if self.gemini_key_2:
            provider_info = detect_provider(api_key=self.gemini_key_2, provider_hint="gemini")
            for model in GEMINI_MODELS:
                self._revolver.add_chamber(
                    name=f"Gemini (Key 2) {model}",
                    url=provider_info["chat_url"],
                    api_key=self.gemini_key_2,
                    model=model,
                    extra_headers=provider_info["headers"],
                    provider="gemini",
                    tier="sprint",
                )

        # Register Groq
        if self.groq_key:
            provider_info = detect_provider(api_key=self.groq_key, provider_hint="groq")
            for model in GROQ_MODELS:
                tier = "heavy" if "70b" in model or "120b" in model else "sprint"
                self._revolver.add_chamber(
                    name=f"Groq {model}",
                    url=provider_info["chat_url"],
                    api_key=self.groq_key,
                    model=model,
                    extra_headers=provider_info["headers"],
                    provider="groq",
                    tier=tier,
                )

        self._initialized = True
        logger.info("Revolver initialized with %d chamber(s)", len(self._revolver._chambers))

    async def generate(self, prompt: str, system_prompt: str | None = None) -> str:
        """
        Send prompt to the first available provider using hedged racing.
        Falls through to next provider on rate-limit/quota errors.
        Updates `last_used_provider` on each successful call.
        """
        await self._ensure_initialized()

        if not self._revolver or not self._revolver._chambers:
            raise RuntimeError(
                "Revolver: No API keys configured. "
                "Set OPENROUTER_KEY, GEMINI_KEY_1, GEMINI_KEY_2, and/or GROQ_KEY."
            )

        # Use custom system prompt if provided, otherwise use default
        if system_prompt:
            self._revolver.system_prompt = system_prompt

        try:
            result = await self._revolver.ask(prompt)
            return result
        except Exception as exc:
            logger.error("Revolver: All providers exhausted. Last error: %s", exc)
            raise RuntimeError(f"All Revolver providers exhausted. Last error: {exc}") from exc

    async def close(self) -> None:
        """Close the underlying AsyncRevolver connection pool."""
        if self._revolver:
            await self._revolver.aclose()
            self._revolver = None
            self._initialized = False