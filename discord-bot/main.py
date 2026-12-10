"""
Zero — Discord bot entry point.

Start order:
  1. Flask web server (background Thread) — binds PORT immediately for Render
  2. Discord bot (main thread, bot.run) — keeps the process alive 24/7
  MongoDB and cogs are loaded inside setup_hook before the bot connects.
"""

import logging
import os
import sys
from datetime import datetime, timezone
from threading import Thread

import discord
from discord.ext import commands
from flask import Flask

from conversation_manager import ConversationManager
from db import Database
from zero_revolver import Revolver

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("zero")

# ── Flask app ─────────────────────────────────────────────────────────────────
app = Flask(__name__)

@app.route("/")
def home():
    return "Zero Bot is Running", 200

@app.route("/health")
def health():
    return {"status": "ok", "bot": "Zero"}, 200

def run_flask():
    port = int(os.environ.get("PORT", "5001"))
    app.run(host="0.0.0.0", port=port, use_reloader=False)

# ── Prefix ────────────────────────────────────────────────────────────────────

PREFIXES = ("$", "zero ")


def get_prefix(bot: commands.Bot, message: discord.Message) -> list[str]:
    """Use `$`; 'zero ' still works so old habits do not break."""
    content = message.content or ""
    for prefix in PREFIXES:
        if content[: len(prefix)].lower() == prefix:
            return [content[: len(prefix)]]
    return []


# ── Bot setup ─────────────────────────────────────────────────────────────────

intents = discord.Intents.default()
intents.message_content = True

bot = commands.Bot(
    command_prefix=get_prefix,
    intents=intents,
    help_command=None,
    case_insensitive=True,
)

# Shared singletons — accessible from all cogs via bot.*
bot.revolver = Revolver()                # type: ignore[attr-defined]
bot.conv_manager = ConversationManager() # type: ignore[attr-defined]
bot.db = Database()                      # type: ignore[attr-defined]
bot.start_time: datetime | None = None   # type: ignore[attr-defined]  set in on_ready


# ── setup_hook — runs before bot connects, inside the event loop ───────────────

async def _setup_hook() -> None:
    """Load cogs and connect to MongoDB before the bot goes online."""
    cogs = [
        "cogs.general",
        "cogs.server_architect",
        "cogs.bot_integrator",
        "cogs.admin",
    ]
    for cog in cogs:
        await bot.load_extension(cog)
        logger.info("Loaded cog: %s", cog)

    mongo_uri = os.environ.get("MONGO_URI")
    if mongo_uri:
        try:
            await bot.db.init(mongo_uri)
        except Exception as exc:
            logger.error("MongoDB connection failed: %s — running without persistence.", exc)
    else:
        logger.warning("MONGO_URI not set — running without persistence.")

bot.setup_hook = _setup_hook  # type: ignore[method-assign]


# ── Lifecycle ─────────────────────────────────────────────────────────────────

@bot.event
async def on_ready() -> None:
    bot.start_time = datetime.now(timezone.utc)  # type: ignore[attr-defined]
    logger.info("Zero is online as %s (ID: %s)", bot.user, bot.user.id)

    if not bot.guilds:
        logger.warning("Zero is in no servers — use the invite link to add it.")
    for guild in bot.guilds:
        me = guild.me
        perms = me.guild_permissions if me else None
        logger.info(
            "Guild: %s (ID: %s) — members: %s — channels: %s — admin: %s — manage_channels: %s — view_channel: %s — send_messages: %s",
            guild.name,
            guild.id,
            guild.member_count,
            len(guild.channels),
            perms.administrator if perms else "unknown",
            perms.manage_channels if perms else "unknown",
            perms.view_channel if perms else "unknown",
            perms.send_messages if perms else "unknown",
        )

    await bot.change_presence(
        activity=discord.Activity(
            type=discord.ActivityType.listening,
            name="$help",
        )
    )


async def _log_incoming(message: discord.Message) -> None:
    """Show in the log what Zero actually receives.

    An empty content means the Message Content intent is off in the Discord
    Developer Portal.  A 'zero ' line with no reply means the command was
    parsed but something later failed.
    """
    if message.author.bot:
        return
    content = message.content or ""
    if message.guild is None:
        logger.info("DM message seen (content length %d). Zero commands work in servers only.", len(content))
        return
    if not content:
        logger.warning("Empty message content in #%s — Message Content intent is off in the Developer Portal.", message.channel)
    elif content.startswith("$") or content[:5].lower() == "zero ":
        logger.info("Command message seen in #%s: %r", message.channel, content[:120])


bot.add_listener(_log_incoming, "on_message")


@bot.event
async def on_command_error(ctx: commands.Context, error: commands.CommandError) -> None:
    if isinstance(error, commands.CommandNotFound):
        # "zero " is a prefix too, so "zero I added MEE6" is a sentence, not a typo.
        if (ctx.prefix or "").strip().lower() == "zero":
            return
        rest = (ctx.message.content or "")[len(ctx.prefix or ""):]
        first_word = rest.split(" ", 1)[0]
        if not first_word or not first_word.isalpha():
            return
        await ctx.reply("Unknown command. Try `$help` for a list of commands.")
    elif isinstance(error, commands.NoPrivateMessage):
        await ctx.reply("Zero commands work in servers only.")
    elif isinstance(error, (commands.MissingPermissions, commands.CheckFailure)):
        await ctx.reply("You don't have permission to use that command.")
    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.reply(f"Missing argument: `{error.param.name}`. Check `$help`.")
    else:
        logger.error("Unhandled command error: %s", error)
        await ctx.reply("Something went wrong. Please try again.")


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    token = os.environ.get("DISCORD_TOKEN")
    if not token:
        logger.critical("DISCORD_TOKEN is not set — the bot cannot start.")
        sys.exit(1)

    # 1. Start Flask in a background thread so Render port binds instantly
    flask_thread = Thread(target=run_flask)
    flask_thread.daemon = True
    flask_thread.start()

    # 2. Run the Discord bot in the main thread to keep the application alive 24/7
    print("Starting Discord Bot...")
    bot.run(token)
