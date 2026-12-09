"""
General cog — utility commands available to everyone.

Commands
--------
zero ping    — Latency check.
zero help    — Full command reference embed.

Every command here also works as a slash command (/ping, /help).
"""

import logging

import discord
from discord.ext import commands

logger = logging.getLogger(__name__)


def help_embed() -> discord.Embed:
    """Build the command reference embed (also used by the private channel)."""
    embed = discord.Embed(
        title="Zero — Command Reference",
        description="Use `zero <command>` or the slash commands (`/design`, `/build` …).",
        color=discord.Color.blurple(),
    )

    embed.add_field(
        name="⚙️ Utility",
        value=(
            "`zero ping` — Latency check.\n"
            "`zero help` — Show this message."
        ),
        inline=False,
    )

    embed.add_field(
        name="🏗️ Server Builder  *(owner or authorized)*",
        value=(
            "`zero design <theme> [style]` — Generate and save a blueprint.\n"
            "  Styles: `Architect` (default) · `Minimal` · `Aesthetic` · `Pro`\n"
            "`zero preview` — Show the current saved blueprint.\n"
            "`zero modify <request>` — AI-edit the blueprint and show a diff.\n"
            "`zero build` — Add the blueprint to the server (keeps what exists).\n"
            "`zero export` — Download the blueprint as a `.json` file.\n"
            "`zero import` — Load a blueprint from a `.json` file.\n"
            "`zero create a server` — Legacy alias for `zero design`."
        ),
        inline=False,
    )

    embed.add_field(
        name="💣 Destructive  *(owner only)*",
        value=(
            "`zero wipe` — Wipe **all** channels, categories, and roles.\n"
            "  *(Auto-backup saved first. The private Zero channel stays.)*"
        ),
        inline=False,
    )

    embed.add_field(
        name="🗄️ Backup & Restore  *(owner or authorized / owner only)*",
        value=(
            "`zero backup [name]` — Snapshot the current server structure.\n"
            "`zero undo` — Put back the previous structure from the latest backup.\n"
            "`zero restore` — List backups and recreate one (non-destructive)."
        ),
        inline=False,
    )

    embed.add_field(
        name="🤖 Bot Integrator  *(Manage Channels required)*",
        value=(
            "`zero setup <bot>` — Create dedicated channels for a bot.\n"
            "`Zero, I added <bot>` — Auto-detected; channels created instantly."
        ),
        inline=False,
    )

    embed.add_field(
        name="🔑 Authorization  *(owner only)*",
        value=(
            "`zero authorize @user/role` — Grant Zero command access.\n"
            "`zero deauthorize @user/role` — Revoke access.\n"
            "`zero authorized` — List authorized users & roles.\n"
            "`zero bots` — List all bots Zero has integrated."
        ),
        inline=False,
    )

    embed.set_footer(text="Powered by Zero × Revolver LLM · Persistence by MongoDB")
    return embed


class General(commands.Cog):
    """General utility commands."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    # ── ping ──────────────────────────────────────────────────────────────────

    @commands.hybrid_command(name="ping")
    async def ping(self, ctx: commands.Context) -> None:
        """Quick latency check."""
        latency_ms = round(self.bot.latency * 1000)
        await ctx.reply(f"Pong! Latency: **{latency_ms} ms**")

    # ── help ──────────────────────────────────────────────────────────────────

    @commands.hybrid_command(name="help")
    async def help_command(self, ctx: commands.Context) -> None:
        """Full command reference embed."""
        await ctx.reply(embed=help_embed())


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(General(bot))
