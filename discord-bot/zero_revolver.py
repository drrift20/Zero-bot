"""
Zero Revolver — wrapper around REVOLVER-SYSTEM's AsyncRevolver.

Provides the same interface as the old cascading Revolver:
- generate(prompt, system_prompt) -> str
- last_used_provider attribute for status reporting

Uses REVOLVER-SYSTEM's advanced features:
- Staggered hedged racing
- Adaptive health scoring & circuit breakers
- Judge for auto-repair
- Universal provider detection (Gemini, Groq, etc.)
"""

import os
import logging
from typing import Optional, Any

from revolver import AsyncRevolver, detect_provider

logger = logging.getLogger(__name__)


class ZeroRevolver(AsyncRevolver):
    """AsyncRevolver subclass that tracks the last used chamber."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._last_chamber_name: str = "Unknown"

    async def ask(self, *args, **kwargs) -> Any:
        # We need to track which chamber succeeded
        # Override to capture the chamber name
        # Since the parent doesn't expose this easily, we'll use a workaround:
        # Check which chamber was healthiest before the call, and after success
        # assume it was the one that responded.
        # But a better approach: wrap _acall_chamber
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

    Priority order (matching original behavior):
      1. Gemini via GEMINI_KEY_1
      2. Gemini via GEMINI_KEY_2
      3. Groq via GROQ_KEY (llama-3.3-70b-versatile)

    After every successful call, `last_used_provider` is updated so other parts
    of the bot (e.g. zero status) can report which provider is currently active.
    """

    def __init__(self) -> None:
        self.gemini_key_1: str | None = os.environ.get("GEMINI_KEY_1")
        self.gemini_key_2: str | None = os.environ.get("GEMINI_KEY_2")
        self.groq_key: str | None = os.environ.get("GROQ_KEY")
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

        # Register providers in priority order
        if self.gemini_key_1:
            provider_info = detect_provider(api_key=self.gemini_key_1, provider_hint="gemini")
            self._revolver.add_chamber(
                name="Gemini (Key 1)",
                url=provider_info["chat_url"],
                api_key=self.gemini_key_1,
                model="gemini-2.0-flash",
                extra_headers=provider_info["headers"],
                provider="gemini",
            )

        if self.gemini_key_2:
            provider_info = detect_provider(api_key=self.gemini_key_2, provider_hint="gemini")
            self._revolver.add_chamber(
                name="Gemini (Key 2)",
                url=provider_info["chat_url"],
                api_key=self.gemini_key_2,
                model="gemini-2.0-flash",
                extra_headers=provider_info["headers"],
                provider="gemini",
            )

        if self.groq_key:
            provider_info = detect_provider(api_key=self.groq_key, provider_hint="groq")
            self._revolver.add_chamber(
                name="Groq (llama-3.3-70b)",
                url=provider_info["chat_url"],
                api_key=self.groq_key,
                model="llama-3.3-70b-versatile",
                extra_headers=provider_info["headers"],
                provider="groq",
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
                "Set GEMINI_KEY_1, GEMINI_KEY_2, and/or GROQ_KEY."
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