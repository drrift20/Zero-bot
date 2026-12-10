"""
Bot Integrator — Phase 2 + 3 feature.

Listens for explicit bot-setup requests and automatically creates
dedicated channels tailored to the named bot.

Persistence (MongoDB)
---------------------
- Logs each integrated bot (name, channels created, requester) to custom_bots collection.
- Deduplicates: updating the record if the bot was set up before.

Triggers
--------
Prefix commands:
  $setup <bot_name>           — explicit setup wizard

Natural-language (on_message, no prefix required):
  "Zero, I added <bot>"
  "Zero, set up a music bot"
"""

import asyncio
import json
import logging
import re

import discord
from discord.ext import commands

from conversation_manager import ConversationManager

logger = logging.getLogger(__name__)

_BOT_CHANNELS_SYSTEM = (
    "You are a Discord server admin assistant. "
    "Given a bot name or type, suggest 1-2 dedicated text channels to create for it. "
    "Return ONLY a valid JSON array, no markdown, no explanation:\n"
    '[{"name":"<lowercase-hyphen>","topic":"<short channel topic string>"}]'
)

_ADDED_PATTERN = re.compile(
    r"i(?:'ve|have)?\s+(?:just\s+)?added\s+(.+)",
    re.IGNORECASE,
)
_SETUP_PATTERN = re.compile(
    r"set\s*up\s+(?:a\s+|an\s+)?(?:the\s+)?(.+)",
    re.IGNORECASE,
)


def _extract_json(text: str) -> str:
    text = re.sub(r"^```(?:json)?", "", text.strip(), flags=re.MULTILINE)
    text = re.sub(r"```$", "", text.strip(), flags=re.MULTILINE)
    return text.strip()


def _strip_zero_prefix(content: str) -> str | None:
    m = re.match(r"^zero[,\s]+(.+)", content.strip(), re.IGNORECASE)
    return m.group(1).strip() if m else None


def _safe_channel_name(name: str) -> str:
    """Discord allows lowercase letters, digits, dashes and underscores only."""
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", str(name).lower()).strip("-_")
    return (cleaned or "bot-commands")[:100]


class BotIntegrator(commands.Cog):

    def __init__(self, bot: commands.Bot, conv: ConversationManager) -> None:
        self.bot = bot
        self.conv = conv

    # ── Explicit command ───────────────────────────────────────────────────────

    @commands.command(name="setup")
    @commands.guild_only()
    @commands.has_permissions(manage_channels=True)
    async def setup_bot(self, ctx: commands.Context, *, bot_name: str) -> None:
        """Create dedicated channels for a specific bot. Usage: `$setup <bot_name>`"""
        await self._provision_bot(ctx.channel, ctx.guild, bot_name, ctx.author)

    @setup_bot.error
    async def setup_bot_error(self, ctx: commands.Context, error: commands.CommandError) -> None:
        if isinstance(error, commands.MissingRequiredArgument):
            await ctx.reply("Please specify a bot name. Example: `$setup MEE6`")
        elif isinstance(error, commands.MissingPermissions):
            await ctx.reply("You need **Manage Channels** permission to use this command.")
        else:
            logger.error("setup_bot error: %s", error)
            await ctx.reply("Something went wrong. Please try again.")

    # ── Natural-language listener ──────────────────────────────────────────────

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or not message.guild:
            return
        if self.conv.is_active_in(message.author.id, message.channel.id):
            return

        # Only react to "zero[,] …" messages (NOT bare prefix commands like "zero help")
        after = _strip_zero_prefix(message.content)
        if after is None:
            return
        
        # Allow natural language: "zero I added X" or "zero set up X" 
        # but NOT prefix commands like "zero help", "zero ping", etc.
        # Check if it's a known prefix command first
        prefix_cmds = ("help", "ping", "status", "design", "create", "preview", "modify", 
                       "build", "wipe", "backup", "restore", "setup", "authorize", 
                       "deauthorize", "authorized", "bots")
        if message.content[:5].lower() == "zero " and not re.match(
            r"^zero,", message.content, re.IGNORECASE
        ):
            # Check if it's a known prefix command
            cmd_word = message.content[5:].split()[0].lower() if len(message.content) > 5 else ""
            if cmd_word in prefix_cmds:
                return
            # Otherwise it might be natural language like "zero I added..." - let it through

        m = _ADDED_PATTERN.match(after)
        if m:
            await self._confirm_and_provision(message, m.group(1).strip().rstrip("."))
            return

        m = _SETUP_PATTERN.match(after)
        if m:
            await self._confirm_and_provision(message, m.group(1).strip().rstrip("."))
            return

    # ── Core logic ────────────────────────────────────────────────────────────

    async def _confirm_and_provision(
        self, message: discord.Message, bot_name: str
    ) -> None:
        requester: discord.Member = message.author  # type: ignore[assignment]
        if not requester.guild_permissions.manage_channels:
            await message.reply(
                "You need **Manage Channels** permission to set up bots."
            )
            return
        if not message.guild.me.guild_permissions.manage_channels:
            await message.reply(
                f"I noticed you added **{bot_name}**! "
                "I need **Manage Channels** permission to set up its channels."
            )
            return
        await message.reply(
            f"Got it! You've added **{bot_name}**. Setting up a dedicated space… 🛠️"
        )
        await self._provision_bot(message.channel, message.guild, bot_name, message.author)

    async def _provision_bot(
        self,
        channel: discord.abc.Messageable,
        guild: discord.Guild,
        bot_name: str,
        requester: discord.Member,
    ) -> None:
        # ── Generate channel suggestions via LLM ──
        suggestions: list[dict] = []
        try:
            raw = await self.bot.revolver.generate(
                prompt=f'Bot name / type: "{bot_name}"',
                system_prompt=_BOT_CHANNELS_SYSTEM,
            )
            parsed = json.loads(_extract_json(raw))
            if isinstance(parsed, dict):
                parsed = next((v for v in parsed.values() if isinstance(v, list)), [])
            if isinstance(parsed, list):
                suggestions = [s for s in parsed if isinstance(s, dict) and s.get("name")]
        except Exception as exc:
            logger.error("Bot channel generation failed for %s: %s", bot_name, exc)

        if not suggestions:
            suggestions = [
                {
                    "name": f"{bot_name}-commands",
                    "topic": f"Commands for {bot_name}",
                }
            ]

        # ── Find or create Bots category ──
        category = discord.utils.get(guild.categories, name="🤖 Bots & Utilities")
        if not category:
            try:
                category = await guild.create_category("🤖 Bots & Utilities")
                await asyncio.sleep(0.5)
            except discord.Forbidden:
                category = None

        # ── Create channels ──
        created_channels: list[str] = []
        skipped_channels: list[str] = []
        existing = {c.name.lower() for c in guild.channels}

        for s in suggestions[:2]:
            ch_name: str = _safe_channel_name(s.get("name", "bot-commands"))
            ch_topic: str = str(s.get("topic", ""))[:1024]
            if ch_name.lower() in existing:
                skipped_channels.append(ch_name)
                continue
            try:
                new_ch = await guild.create_text_channel(
                    name=ch_name, category=category, topic=ch_topic
                )
                created_channels.append(new_ch.name)
                existing.add(ch_name.lower())
                await asyncio.sleep(0.4)
            except discord.Forbidden:
                skipped_channels.append(ch_name)
            except Exception as exc:
                logger.error("Failed to create channel %s: %s", ch_name, exc)
                skipped_channels.append(ch_name)

        # ── Persist to MongoDB ──
        await self.bot.db.log_custom_bot(
            guild_id=guild.id,
            bot_name=bot_name,
            channels_created=created_channels,
            added_by=requester.id,
        )

        # ── Summary embed ──
        embed = discord.Embed(
            title=f"✅ {bot_name} is all set!",
            description=(
                f"I've prepared a dedicated space for **{bot_name}** in your server. "
                "Configure the bot there and you're good to go! 🎉"
            ),
            color=discord.Color.green(),
        )
        if created_channels:
            embed.add_field(
                name="Created channels",
                value="\n".join(f"`#{c}`" for c in created_channels),
                inline=False,
            )
        if skipped_channels:
            embed.add_field(
                name="Already existed (skipped)",
                value=", ".join(f"`{n}`" for n in skipped_channels),
                inline=False,
            )
        embed.set_footer(text=f"Requested by {requester.display_name} · Saved to database")
        await channel.send(embed=embed)


async def setup(bot: commands.Bot) -> None:
    conv: ConversationManager = bot.conv_manager  # type: ignore[attr-defined]
    await bot.add_cog(BotIntegrator(bot, conv))
