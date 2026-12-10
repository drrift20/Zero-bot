"""
Server Architect — AI-powered multi-stage server setup system.

Commands
--------
$design [theme] [style]  — Generate and save a server blueprint (draft).
$create a server         — Legacy alias; starts the design flow.
$preview                 — Show the current saved blueprint.
$modify <request>        — AI-edit the blueprint and display a diff.
$build                   — Add the blueprint to the server (never removes what exists).
$undo                    — Recreate the newest backup (non-destructive).
$export / $import        — Save or load a blueprint as a JSON file.
$wipe                    — Destructive full wipe (owner only). Auto-backs up first.
$backup [name]           — Manually snapshot the current server structure.
$restore                 — List saved backups and restore one.

Workflow
--------
design → (preview / modify as many times as needed) → build

Partial Build Handling
----------------------
If `$build` is interrupted (e.g. rate limit after 5 of 10 channels), the partial
IDs are saved to MongoDB and the blueprint stays intact.  On the next `$build`,
Zero detects the partial state, offers to clean it up, and retries from scratch using
the saved blueprint.  The blueprint is ONLY cleared on FULL success.

Styles
------
Four Zero-branded styles alter how the AI generates the structure:
  Architect (default) — rich, full structure
  Minimal             — lean, essential channels only
  Aesthetic           — emoji-heavy, vibe-forward
  Pro                 — no emojis, enterprise naming

Persistence (MongoDB)
---------------------
guild_configs.current_blueprint  — draft blueprint (cleared after full build)
guild_configs.partial_build      — True if last build was incomplete
guild_configs.*_ids              — IDs of every Zero-created resource
server_backups                   — per-guild structure snapshots
"""

import asyncio
import io
import json
import logging
import re
from datetime import UTC, datetime

import discord
from conversation_manager import ConversationManager
from discord.ext import commands

logger = logging.getLogger(__name__)

# ── Conversation phases ────────────────────────────────────────────────────────
CONTROL_CHANNEL_NAME = "zero-control"

PHASE_DESIGN_THEME = "awaiting_design_theme"
PHASE_YUA_FIRST    = "awaiting_yua_first"
PHASE_YUA_FINAL    = "awaiting_yua_final"

# ── Styles ────────────────────────────────────────────────────────────────────
STYLE_ALIASES: dict[str, str] = {
    "architect": "Architect",
    "minimal":   "Minimal",
    "aesthetic": "Aesthetic",
    "pro":       "Pro",
}
STYLE_EMOJIS: dict[str, str] = {
    "Architect": "🏛️",
    "Minimal":   "⚡",
    "Aesthetic": "✨",
    "Pro":       "💼",
}
_STYLE_DESCRIPTIONS: dict[str, str] = {
    "Architect": "Rich & detailed — 5-6 categories, themed channels, full role set.",
    "Minimal":   "Lean & clean — 3-4 categories, essentials only, few roles.",
    "Aesthetic": "Vibe-forward — heavy emojis, expressive channel names, lifestyle feel.",
    "Pro":       "Professional — no emojis in names, enterprise-style structure.",
}
_STYLE_INSTRUCTIONS: dict[str, str] = {
    "Architect": (
        "Generate a rich structure: 5-6 categories, 3-4 channels each, emoji-prefixed "
        "category names, themed channel topics, 5-6 roles with theme-appropriate names. "
        "Assign sensible permission integers: Administrator=8, Moderator=11270, "
        "Member=3072, Guest=1024."
    ),
    "Minimal": (
        "Keep it lean: 3-4 categories max, 2-3 essential channels each, minimal emojis, "
        "3-4 basic roles only (Admin, Moderator, Member, Bot). "
        "Assign sensible permission integers: Administrator=8, Moderator=11270, "
        "Member=3072, Guest=1024."
    ),
    "Aesthetic": (
        "Go vibe-forward: heavy emoji use in ALL names, expressive channel names "
        "(e.g. ✦ vibe-chat, ꒰🌸꒱ selfies), lifestyle formatting, 4-5 stylized roles "
        "with aesthetic names and pastel hex colors. "
        "Assign sensible permission integers: Administrator=8, Moderator=11270, "
        "Member=3072, Guest=1024."
    ),
    "Pro": (
        "Use professional naming: NO emojis anywhere, enterprise-style channel names "
        "(e.g. team-updates, resource-library, announcements), clean role names "
        "(Administrator, Moderator, Member, Guest), business-appropriate structure. "
        "Assign sensible permission integers: Administrator=8, Moderator=11270, "
        "Member=3072, Guest=1024."
    ),
}

# ── LLM prompts ───────────────────────────────────────────────────────────────

def _structure_system(style: str) -> str:
    """Build the structure-generation system prompt with the chosen style injected."""
    instruction = _STYLE_INSTRUCTIONS.get(style, _STYLE_INSTRUCTIONS["Architect"])
    return (
        "You are an expert Discord server architect. "
        "Return ONLY valid JSON — no markdown fences, no explanation. "
        "Use this exact schema:\n"
        '{"categories":[{"name":"<category name>","channels":[{"name":"<channel-name>","type":"text|voice"}]}],'
        '"roles":[{"name":"<Role Name>","color":"<6-digit hex no #>","hoist":true,"permissions":"<int>"}]}\n'
        f"Style instruction: {instruction}\n"
        "Always include an Info/Rules category and a Bot-Commands category. "
        "Tailor ALL content to the given theme."
    )


_MODIFY_SYSTEM = (
    "You are an expert Discord server architect editing an existing server blueprint. "
    "You receive the CURRENT blueprint as JSON and a modification request. "
    "Return ONLY the COMPLETE updated blueprint as valid JSON — no markdown, no explanation. "
    "Apply the change precisely and minimally, preserving everything else. "
    'Schema: {"categories":[{"name":"...","channels":[{"name":"...","type":"text|voice"}]}],'
    '"roles":[{"name":"...","color":"...","hoist":true,"permissions":"<int>"}]}'
)

_BOTS_SYSTEM = (
    "You are a Discord bot expert. "
    "Given a server theme, suggest exactly 2 well-known Discord bots "
    "(NOT Yua, NOT generic bots like MEE6 unless truly theme-relevant). "
    "Return ONLY a valid JSON array, no markdown:\n"
    '[{"name":"<BotName>","purpose":"<one sentence>"}]'
)


# ── Pure helpers ──────────────────────────────────────────────────────────────

def _extract_json(text: str) -> str:
    """Extract the first balanced JSON object or array from text.
    Handles markdown fences, prose before/after, and nested structures."""
    text = text.strip()

    # First, try to extract from markdown code fences
    fence_pattern = r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```"
    matches = re.findall(fence_pattern, text, flags=re.DOTALL | re.MULTILINE)
    if matches:
        return matches[0].strip()

    # Fallback: find first balanced {...} or [...]
    def find_balanced(s: str, open_char: str, close_char: str) -> str | None:
        start = s.find(open_char)
        if start == -1:
            return None
        count = 0
        in_string = False
        escape = False
        for i, ch in enumerate(s[start:], start=start):
            if escape:
                escape = False
                continue
            if ch == "\\":
                escape = True
                continue
            if ch == '"' and not escape:
                in_string = not in_string
                continue
            if in_string:
                continue
            if ch == open_char:
                count += 1
            elif ch == close_char:
                count -= 1
                if count == 0:
                    return s[start:i+1]
        return None

    # Take whichever comes first in the text: array or object.
    obj_i = text.find("{")
    arr_i = text.find("[")
    order = [("[", "]"), ("{", "}")] if arr_i != -1 and (obj_i == -1 or arr_i < obj_i) else [("{", "}"), ("[", "]")]
    for open_char, close_char in order:
        result = find_balanced(text, open_char, close_char)
        if result:
            return result

    # Last resort: return stripped text
    return text


def _normalize_blueprint(data) -> dict:
    """Accept the shapes an LLM returns and give back {categories, roles}.

    Models sometimes answer with a bare array of categories, or wrap the
    blueprint in another object.  Without this, `data.get(...)` fails on a list.
    """
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and ("categories" in item or "roles" in item):
                return _normalize_blueprint(item)
        cats = [x for x in data if isinstance(x, dict) and "channels" in x]
        return {"categories": cats, "roles": []}

    if not isinstance(data, dict):
        return {"categories": [], "roles": []}

    if "categories" in data or "roles" in data:
        cats = data.get("categories") or []
        roles = data.get("roles") or []
        cats = [c for c in cats if isinstance(c, dict) and c.get("name")]
        roles = [r for r in roles if isinstance(r, dict) and r.get("name")]
        return {"categories": cats, "roles": roles}

    for key in ("blueprint", "server", "structure", "data", "result"):
        if key in data:
            return _normalize_blueprint(data[key])

    return {"categories": [], "roles": []}


def _positive(text: str) -> bool:
    """Check if text expresses agreement/confirmation using word-boundary matching."""
    text_lower = text.lower().strip()
    # Check "no" first
    if re.search(r"\b(no|nope|cancel|stop|don't)\b", text_lower):
        return False
    if re.search(r"\b(yes|yeah|yep|sure|ok|okay|do it|go ahead)\b", text_lower):
        return True
    return False


def _negative(text: str) -> bool:
    """Check if text expresses refusal/negation using word-boundary matching."""
    text_lower = text.lower().strip()

    # Single-word matches with word boundaries
    single_words = ("no", "nah", "nope", "skip", "pass", "cancel", "stop", "never", "negative")
    for w in single_words:
        if re.search(rf"\b{re.escape(w)}\b", text_lower):
            return True

    # "don't" / "dont" with word boundary
    if re.search(r"\bdon'?t\b", text_lower):
        return True

    # Multi-word phrases
    phrases = ("do not", "dont want", "not now", "no thanks", "no thank")
    for p in phrases:
        if p in text_lower:
            return True

    return False


def _parse_theme_style(args: str) -> tuple[str, str]:
    """
    Split e.g. 'Gaming Minimal' → ('Gaming', 'Minimal').
    If the last word is a known style alias it is extracted; otherwise the full
    string is treated as the theme and style defaults to 'Architect'.
    """
    parts = args.strip().split()
    if len(parts) >= 2 and parts[-1].lower() in STYLE_ALIASES:
        return " ".join(parts[:-1]), STYLE_ALIASES[parts[-1].lower()]
    return args.strip(), "Architect"


def _parse_color(hex_str: str) -> discord.Color:
    try:
        return discord.Color(int(hex_str.strip().lstrip("#"), 16))
    except Exception:
        return discord.Color.blurple()


def _channel_tree(categories: list[dict]) -> str:
    lines = []
    for cat in categories:
        if not isinstance(cat, dict):
            continue
        lines.append(f"\n**{cat.get('name', 'Unnamed')}**")
        for ch in cat.get("channels", []) or []:
            if not isinstance(ch, dict):
                continue
            icon = "🔊" if ch.get("type") == "voice" else "#"
            lines.append(f"  {icon} {ch.get('name', 'channel')}")
    return "\n".join(lines)


def _blueprint_summary_embed(theme: str, style: str, categories: list[dict], roles: list[dict]) -> discord.Embed:
    """Compact embed shown right after a design or modify operation."""
    total_channels = sum(len(c.get("channels", [])) for c in categories)
    emoji = STYLE_EMOJIS.get(style, "🏗️")
    embed = discord.Embed(
        title=f"📐 Blueprint Ready — **{theme}**",
        description=(
            f"Style: {emoji} **{style}** — {_STYLE_DESCRIPTIONS.get(style, '')}\n\n"
            f"**{len(categories)}** categories · **{total_channels}** channels · **{len(roles)}** roles\n\n"
            "Use `$preview` for the full structure, `$modify <request>` to tweak it, "
            "or `$build` to create everything."
        ),
        color=discord.Color.blurple(),
    )
    return embed


def _full_preview_embed(theme: str, style: str, categories: list[dict], roles: list[dict]) -> discord.Embed:
    """Full preview embed with channel tree and role list."""
    total_channels = sum(len(c.get("channels", [])) for c in categories)
    emoji = STYLE_EMOJIS.get(style, "🏗️")
    embed = discord.Embed(
        title=f"🏗️ Blueprint Preview — {emoji} **{theme}** ({style})",
        description="Here's the full planned structure. Use `$build` to create it.",
        color=discord.Color.blurple(),
    )
    tree = _channel_tree(categories)
    if len(tree) > 1020:
        tree = tree[:1017] + "…"
    embed.add_field(name="📁 Categories & Channels", value=tree or "None", inline=False)
    if roles:
        role_lines = "\n".join(
            f"• **{r.get('name', 'Role')}**" + (" *(hoisted)*" if r.get("hoist") else "")
            for r in roles if isinstance(r, dict)
        )
        if len(role_lines) > 1020:
            role_lines = role_lines[:1017] + "…"
        embed.add_field(name="🎭 Roles", value=role_lines, inline=False)
    embed.set_footer(text=f"{len(categories)} categories · {total_channels} channels · {len(roles)} roles")
    return embed


def _add_skipped_field(
    embed: discord.Embed,
    skipped_channels: list[str],
    skipped_roles: list[str],
    skipped_categories: list[str] | None = None,
) -> None:
    """Show what a build left alone because the name already existed."""
    skipped_categories = skipped_categories or []
    skipped = (
        [f"📁 `{n}`" for n in skipped_categories[:10]]
        + [f"`{n}`" for n in skipped_roles[:10]]
        + [f"`#{n}`" for n in skipped_channels[:10]]
    )
    if not skipped:
        return
    extra = (
        len(skipped_roles) + len(skipped_channels) + len(skipped_categories)
    ) - len(skipped)
    text = ", ".join(skipped)
    if extra > 0:
        text += f" …and {extra} more"
    embed.add_field(name="⏭️ Skipped (already exists)", value=text, inline=False)


def _compute_diff(old: dict, new: dict) -> str:
    """Return a human-readable summary of structural changes between two blueprints."""
    lines: list[str] = []

    # Categories: add/remove + property changes (none currently tracked beyond name)
    old_cats = {c["name"]: c for c in old.get("categories", []) if isinstance(c, dict) and c.get("name")}
    new_cats = {c["name"]: c for c in new.get("categories", []) if isinstance(c, dict) and c.get("name")}
    for name in sorted(new_cats.keys() - old_cats.keys()):
        lines.append(f"`+` 📁 Category **{name}** added")
    for name in sorted(old_cats.keys() - new_cats.keys()):
        lines.append(f"`-` 📁 Category **{name}** removed")

    # Channels: add/remove + property changes (type, topic)
    def _collect_channels(cats: list[dict]) -> dict[str, dict]:
        found: dict[str, dict] = {}
        for c in cats or []:
            if not isinstance(c, dict):
                continue
            for ch in c.get("channels", []) or []:
                if isinstance(ch, dict) and ch.get("name"):
                    found[ch["name"]] = ch
        return found

    old_chs = _collect_channels(old.get("categories", []))
    new_chs = _collect_channels(new.get("categories", []))

    for name in sorted(new_chs.keys() - old_chs.keys()):
        lines.append(f"`+` # Channel **{name}** added")
    for name in sorted(old_chs.keys() - new_chs.keys()):
        lines.append(f"`-` # Channel **{name}** removed")

    # Channel property changes
    for name in sorted(old_chs.keys() & new_chs.keys()):
        old_ch = old_chs[name]
        new_ch = new_chs[name]
        changes = []
        if old_ch.get("type") != new_ch.get("type"):
            changes.append(f"type: `{old_ch.get('type')}` → `{new_ch.get('type')}`")
        old_topic = old_ch.get("topic") or ""
        new_topic = new_ch.get("topic") or ""
        if old_topic != new_topic:
            changes.append("topic changed")
        if changes:
            lines.append(f"`~` # Channel **{name}** — {', '.join(changes)}")

    # Roles: add/remove + property changes (color, hoist, permissions)
    old_roles = {r["name"]: r for r in old.get("roles", []) if isinstance(r, dict) and r.get("name")}
    new_roles = {r["name"]: r for r in new.get("roles", []) if isinstance(r, dict) and r.get("name")}
    for name in sorted(new_roles.keys() - old_roles.keys()):
        lines.append(f"`+` 🎭 Role **{name}** added")
    for name in sorted(old_roles.keys() - new_roles.keys()):
        lines.append(f"`-` 🎭 Role **{name}** removed")

    # Role property changes
    for name in sorted(old_roles.keys() & new_roles.keys()):
        old_r = old_roles[name]
        new_r = new_roles[name]
        changes = []
        if old_r.get("color") != new_r.get("color"):
            old_c = old_r.get("color", "?")
            new_c = new_r.get("color", "?")
            changes.append(f"color: `#{old_c}` → `#{new_c}`")
        if old_r.get("hoist") != new_r.get("hoist"):
            changes.append(f"hoist: `{old_r.get('hoist')}` → `{new_r.get('hoist')}`")
        if old_r.get("permissions") != new_r.get("permissions"):
            changes.append("permissions changed")
        if changes:
            lines.append(f"`~` 🎭 Role **{name}** — {', '.join(changes)}")

    return "\n".join(lines) if lines else "No structural changes detected."


# ── Discord UI Views ──────────────────────────────────────────────────────────

class ConfirmBuildView(discord.ui.View):
    """Ask how to build: keep the old structure, or replace it completely."""

    def __init__(
        self,
        cog: "ServerArchitect",
        author_id: int,
        guild: discord.Guild,
        theme: str,
        style: str,
        categories: list[dict],
        roles: list[dict],
    ) -> None:
        super().__init__(timeout=180)
        self.cog        = cog
        self.author_id  = author_id
        self.guild      = guild
        self.theme      = theme
        self.style      = style
        self.categories = categories
        self.roles      = roles
        self.message: discord.Message | None = None

    def _disable_all(self) -> None:
        for item in self.children:
            item.disabled = True  # type: ignore[attr-defined]

    async def on_timeout(self) -> None:
        self._disable_all()
        if self.message:
            try:
                await self.message.edit(
                    content="⏱️ Timed out. Run `$build` again when you're ready.",
                    embed=None, view=self,
                )
            except Exception:
                pass

    async def _run(self, interaction: discord.Interaction, replace: bool, note: str) -> None:
        """Start the build in the chosen mode."""
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("This isn't your build.", ephemeral=True)
            return
        self._disable_all()
        await interaction.response.edit_message(content=f"⚙️ {note}…", embed=None, view=self)
        progress_msg = interaction.message
        try:
            await self.cog._execute_full_build(
                channel=interaction.channel,
                guild=self.guild,
                theme=self.theme,
                style=self.style,
                categories=self.categories,
                roles=self.roles,
                author_id=self.author_id,
                progress_msg=progress_msg,
                replace=replace,
            )
        except Exception as exc:
            logger.exception("Full build failed unexpectedly: %s", exc)
            try:
                await progress_msg.edit(
                    content="⚠️ Something went wrong. Blueprint is still saved — `$build` to retry.",
                    embed=None, view=None,
                )
            except Exception:
                pass
        self.stop()

    @discord.ui.button(label="Keep Old & Add New", emoji="➕", style=discord.ButtonStyle.success)
    async def merge(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._run(interaction, replace=False, note="Keeping the old structure and adding the new one")

    @discord.ui.button(label="Replace Everything", emoji="🔁", style=discord.ButtonStyle.danger)
    async def replace(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._run(interaction, replace=True, note="Replacing everything with the new blueprint")

    @discord.ui.button(label="❌ Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("This isn't your build.", ephemeral=True)
            return
        self._disable_all()
        await interaction.response.edit_message(
            content="Build cancelled. Your blueprint is still saved — `$build` anytime.",
            embed=None, view=self,
        )
        self.stop()


class ConfirmWipeView(discord.ui.View):
    """Shown for `$wipe` — requires explicit confirmation before destroying everything."""

    def __init__(self, cog: "ServerArchitect", ctx: commands.Context, has_blueprint: bool) -> None:
        super().__init__(timeout=60)
        self.cog           = cog
        self.ctx           = ctx
        self.has_blueprint = has_blueprint
        self.message: discord.Message | None = None

    def _disable_all(self) -> None:
        for item in self.children:
            item.disabled = True  # type: ignore[attr-defined]

    async def on_timeout(self) -> None:
        self._disable_all()
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass

    @discord.ui.button(label="💣 Confirm Wipe", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message("Only the server owner can confirm this.", ephemeral=True)
            return
        self._disable_all()
        await interaction.response.edit_message(content="🗑️ Backing up and wiping…", embed=None, view=self)
        progress_msg = interaction.message
        try:
            await self.cog._execute_wipe(
                channel=interaction.channel,
                guild=self.ctx.guild,
                author_id=self.ctx.author.id,
                has_blueprint=self.has_blueprint,
                progress_msg=progress_msg,
            )
        except Exception as exc:
            logger.error("Wipe failed: %s", exc)
            try:
                await progress_msg.edit(content="⚠️ Wipe failed. Server may be in a partial state.", embed=None, view=None)
            except Exception:
                pass
        self.stop()

    @discord.ui.button(label="❌ Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message("Only the server owner can cancel this.", ephemeral=True)
            return
        self._disable_all()
        await interaction.response.edit_message(content="Wipe cancelled. Nothing was changed.", embed=None, view=self)
        self.stop()


class RestoreSelectView(discord.ui.View):
    """Numbered buttons (up to 5) for selecting a backup to restore."""

    def __init__(
        self,
        cog: "ServerArchitect",
        author_id: int,
        guild: discord.Guild,
        backups: list[dict],
    ) -> None:
        super().__init__(timeout=120)
        self.cog       = cog
        self.author_id = author_id
        self.guild     = guild
        self.backups   = backups
        self.message: discord.Message | None = None

        for i, backup in enumerate(backups[:5]):
            label = f"{i + 1}. {backup['name'][:38]}"
            btn   = discord.ui.Button(label=label, style=discord.ButtonStyle.secondary, row=i)
            btn.callback = self._make_callback(backup)
            self.add_item(btn)

    def _make_callback(self, backup: dict):
        async def callback(interaction: discord.Interaction) -> None:
            if interaction.user.id != self.author_id:
                await interaction.response.send_message("This isn't your restore session.", ephemeral=True)
                return
            for item in self.children:
                item.disabled = True  # type: ignore[attr-defined]
            await interaction.response.edit_message(view=self)
            await self.cog._confirm_restore(
                interaction.channel, self.guild, self.author_id, backup
            )
            self.stop()
        return callback

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True  # type: ignore[attr-defined]
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass


class ConfirmRestoreView(discord.ui.View):
    """Final confirm/cancel before recreating a backup's structure."""

    def __init__(
        self,
        cog: "ServerArchitect",
        author_id: int,
        guild: discord.Guild,
        backup: dict,
    ) -> None:
        super().__init__(timeout=120)
        self.cog       = cog
        self.author_id = author_id
        self.guild     = guild
        self.backup    = backup
        self.message: discord.Message | None = None

    def _disable_all(self) -> None:
        for item in self.children:
            item.disabled = True  # type: ignore[attr-defined]

    async def on_timeout(self) -> None:
        self._disable_all()
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass

    @discord.ui.button(label="🔁 Restore This Backup", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("This isn't your restore session.", ephemeral=True)
            return
        self._disable_all()
        await interaction.response.edit_message(content="🔁 Restoring…", embed=None, view=self)
        progress_msg = interaction.message
        try:
            full_backup = await self.cog.bot.db.get_backup(self.guild.id, self.backup["backup_id"])
            if not full_backup:
                await progress_msg.edit(content="⚠️ Backup not found — it may have been pruned.", embed=None, view=None)
                return
            await self.cog._restore_from_snapshot(self.guild, full_backup["snapshot"], progress_msg)
        except Exception as exc:
            logger.error("Restore failed: %s", exc)
            try:
                await progress_msg.edit(content="⚠️ Restore failed unexpectedly.", embed=None, view=None)
            except Exception:
                pass
        self.stop()

    @discord.ui.button(label="❌ Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("This isn't your restore session.", ephemeral=True)
            return
        self._disable_all()
        await interaction.response.edit_message(content="Restore cancelled.", embed=None, view=self)
        self.stop()


class ModifyBlueprintModal(discord.ui.Modal, title="Modify the blueprint"):
    """Small form so the Modify button needs no command."""

    request = discord.ui.TextInput(
        label="What should change?",
        style=discord.TextStyle.paragraph,
        max_length=500,
        placeholder="add a music-bot-commands channel to Events",
    )

    def __init__(self, cog: "ServerArchitect", author_id: int, guild: discord.Guild) -> None:
        super().__init__()
        self.cog       = cog
        self.author_id = author_id
        self.guild     = guild

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message("🔧 Applying your change…")
        # send_message() returns the callback response, not a message. Fetch the real one.
        try:
            status = await interaction.original_response()
        except Exception as exc:
            logger.warning("Could not fetch modal status message: %s", exc)
            status = None
        await self.cog._run_modify(
            interaction.channel,  # type: ignore[arg-type]
            self.guild,
            self.author_id,
            str(self.request.value),
            status=status,
        )


class BlueprintActionsView(discord.ui.View):
    """Preview / Modify / Build buttons attached to a saved blueprint."""

    def __init__(self, cog: "ServerArchitect", author_id: int, guild: discord.Guild) -> None:
        super().__init__(timeout=600)
        self.cog       = cog
        self.author_id = author_id
        self.guild     = guild
        self.message: discord.Message | None = None

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True  # type: ignore[attr-defined]
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass

    async def _check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "This isn't your blueprint session.", ephemeral=True
            )
            return False
        return True

    @discord.ui.button(label="Preview", emoji="📐", style=discord.ButtonStyle.secondary)
    async def preview_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._check(interaction):
            return
        embed = await self.cog._preview_embed(self.guild)
        if embed is None:
            await interaction.response.send_message(
                "No blueprint on file. Use `$design <theme>` first.", ephemeral=True
            )
            return
        await interaction.response.send_message(embed=embed, view=self.cog._blueprint_view(
            self.author_id, self.guild
        ))

    @discord.ui.button(label="Modify", emoji="✏️", style=discord.ButtonStyle.primary)
    async def modify_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._check(interaction):
            return
        await interaction.response.send_modal(
            ModifyBlueprintModal(self.cog, self.author_id, self.guild)
        )

    @discord.ui.button(label="Build", emoji="🔨", style=discord.ButtonStyle.success)
    async def build_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._check(interaction):
            return
        await interaction.response.defer()
        await self.cog._send_build_prompt(
            interaction.channel, self.guild, self.author_id  # type: ignore[arg-type]
        )


# ── Cog ───────────────────────────────────────────────────────────────────────

class ServerArchitect(commands.Cog):

    def __init__(self, bot: commands.Bot, conv: ConversationManager) -> None:
        self.bot  = bot
        self.conv = conv

    # ── Shared guards ─────────────────────────────────────────────────────────

    async def _is_allowed(self, ctx: commands.Context) -> bool:
        """Server owner always passes; others checked against DB authorized list."""
        if ctx.author.id == ctx.guild.owner_id:
            return True
        role_ids = [r.id for r in ctx.author.roles]
        return await self.bot.db.is_authorized(ctx.guild.id, ctx.author.id, role_ids)

    def _missing_perms(self, guild: discord.Guild) -> list[str]:
        me = guild.me
        if me is None:
            return ["Manage Channels", "Manage Roles"]
        missing = []
        if not me.guild_permissions.manage_channels:
            missing.append("Manage Channels")
        if not me.guild_permissions.manage_roles:
            missing.append("Manage Roles")
        return missing

    def _blueprint_view(self, author_id: int, guild: discord.Guild) -> "BlueprintActionsView":
        """Build the Preview / Modify / Build button row."""
        return BlueprintActionsView(self, author_id, guild)

    # =========================================================================
    # Private control channel
    # =========================================================================

    async def _control_overwrites(self, guild: discord.Guild) -> dict:
        """Everyone hidden; owner, Zero, and authorized users/roles can see it."""
        overwrites: dict = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
        }
        if guild.me:
            overwrites[guild.me] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                embed_links=True,
                attach_files=True,
                read_message_history=True,
                manage_channels=True,
            )
        if guild.owner:
            overwrites[guild.owner] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                manage_channels=True,
            )
        for user_id in await self.bot.db.get_authorized_users(guild.id):
            member = guild.get_member(user_id)
            if member:
                overwrites[member] = discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    read_message_history=True,
                )
        for role_id in await self.bot.db.get_authorized_roles(guild.id):
            role = guild.get_role(role_id)
            if role:
                overwrites[role] = discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    read_message_history=True,
                )
        return overwrites

    async def _ensure_control_channel(
        self, guild: discord.Guild
    ) -> discord.TextChannel | None:
        """Return the private channel, creating it with the help embed if needed."""
        if not self.bot.db.ready or guild.me is None:
            return None

        channel_id = await self.bot.db.get_control_channel_id(guild.id)
        if channel_id:
            existing = guild.get_channel(channel_id)
            if isinstance(existing, discord.TextChannel):
                return existing

        if not guild.me.guild_permissions.manage_channels:
            logger.warning(
                "Cannot create #%s in %s — Manage Channels is missing.",
                CONTROL_CHANNEL_NAME, guild.id,
            )
            return None

        try:
            channel = await guild.create_text_channel(
                CONTROL_CHANNEL_NAME,
                overwrites=await self._control_overwrites(guild),
                topic="Private Zero channel — only the server owner and authorized members can see it.",
                reason="Zero: private control channel",
            )
        except (discord.Forbidden, discord.HTTPException) as exc:
            logger.warning("Could not create control channel in %s: %s", guild.id, exc)
            return None

        await self.bot.db.set_control_channel_id(guild.id, channel.id)
        logger.info("Created private #%s in guild %s", CONTROL_CHANNEL_NAME, guild.id)

        try:
            from cogs.general import help_embed
        except Exception:  # the help cog is loaded first, but never fail on it
            help_embed = None  # type: ignore[assignment]

        embed = help_embed() if help_embed else discord.Embed(
            title="Zero — Command Reference",
            description="Use `$help` to list every command.",
            color=discord.Color.blurple(),
        )
        owner = guild.owner
        if owner:
            embed.description = (
                f"{owner.mention} — this is your private Zero channel.\n"
                "Only you and the members you authorize can see it.\n"
                "Zero never deletes it, not even during `$wipe`."
            )
        try:
            await channel.send(content=owner.mention if owner else None, embed=embed)
        except discord.HTTPException as exc:
            logger.warning("Could not post help in control channel: %s", exc)
        return channel

    async def sync_control_access(
        self,
        guild: discord.Guild,
        target: discord.abc.Snowflake,
        allow: bool,
    ) -> None:
        """Let an authorized user/role see the private channel, or hide it again."""
        if not self.bot.db.ready:
            return
        channel = await self._ensure_control_channel(guild)
        if channel is None:
            return
        try:
            if allow:
                await channel.set_permissions(
                    target,
                    view_channel=True,
                    send_messages=True,
                    read_message_history=True,
                    reason="Zero: authorization granted",
                )
            else:
                await channel.set_permissions(
                    target, overwrite=None, reason="Zero: authorization revoked"
                )
        except (discord.Forbidden, discord.HTTPException) as exc:
            logger.warning("Could not update control channel access: %s", exc)

    @commands.Cog.listener()
    async def on_guild_join(self, guild: discord.Guild) -> None:
        try:
            await self._ensure_control_channel(guild)
        except Exception as exc:
            logger.warning("Control channel setup failed for %s: %s", guild.id, exc)
        logger.info("Joined guild %s — private channel ready", guild.id)

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        for guild in self.bot.guilds:
            try:
                await self._ensure_control_channel(guild)
            except Exception as exc:
                logger.warning("Control channel check failed for %s: %s", guild.id, exc)

    # =========================================================================
    # COMMAND: design
    # =========================================================================

    @commands.command(name="design")
    @commands.guild_only()
    async def design(self, ctx: commands.Context, *, args: str = "") -> None:
        """
        Generate and save a server blueprint.
        Usage: `$design <theme> [style]`
        Styles: Architect (default), Minimal, Aesthetic, Pro
        Example: `$design Gaming Minimal`
        """
        if not await self._is_allowed(ctx):
            await ctx.reply("Only the **server owner** (or an authorized user) can use this command.")
            return
        if self.conv.is_active_in(ctx.author.id, ctx.channel.id):
            await ctx.reply("We're mid-setup! Answer my question above first. 😊")
            return

        if not args.strip():
            # Enter conversational mode — ask for theme
            self.conv.start(
                ctx.author.id,
                phase=PHASE_DESIGN_THEME,
                channel_id=ctx.channel.id,
                guild_id=ctx.guild.id,
            )
            embed = discord.Embed(
                title="📐 Server Designer",
                description=(
                    "I'll design a blueprint tailored to your community.\n\n"
                    "**What is the theme of your server?**\n"
                    "*(e.g. Anime, Gaming, Coding, Music, Study …)*\n\n"
                    "💡 Add a style after the theme for different vibes:\n"
                    "`Gaming Minimal` · `Anime Aesthetic` · `Business Pro`"
                ),
                color=discord.Color.blurple(),
            )
            embed.set_footer(text="Just reply with your theme — no prefix needed.")
            await ctx.send(embed=embed)
            return

        theme, style = _parse_theme_style(args)
        if not theme:
            await ctx.reply("Please provide a theme, e.g. `$design Gaming`.")
            return

        await self._run_design(ctx.channel, ctx.guild, ctx.author, theme, style)

    # ── Legacy alias: zero create a server ────────────────────────────────────

    @commands.command(name="create")
    @commands.guild_only()
    async def create(self, ctx: commands.Context, *, args: str = "") -> None:
        """Legacy entry point. `$create a server` starts the design flow."""
        if args.strip() and "server" not in args.lower():
            await ctx.reply("Try `$design <theme>` to get started!")
            return
        await ctx.invoke(self.design)

    # =========================================================================
    # COMMAND: preview
    # =========================================================================

    @commands.command(name="preview")
    @commands.guild_only()
    async def preview(self, ctx: commands.Context) -> None:
        """Show the current saved blueprint. Usage: `$preview`"""
        if not await self._is_allowed(ctx):
            await ctx.reply("Only the **server owner** (or an authorized user) can view the blueprint.")
            return

        embed = await self._preview_embed(ctx.guild)
        if embed is None:
            await ctx.reply("No blueprint on file. Use `$design <theme>` to create one.")
            return
        view = self._blueprint_view(ctx.author.id, ctx.guild)
        msg  = await ctx.reply(embed=embed, view=view)
        view.message = msg

    # =========================================================================
    # COMMAND: modify
    # =========================================================================

    @commands.command(name="modify")
    @commands.guild_only()
    async def modify(self, ctx: commands.Context, *, request: str) -> None:
        """
        AI-edit the current blueprint and show a diff.
        Usage: `$modify add a music-bot-commands channel to Events`
        """
        if not await self._is_allowed(ctx):
            await ctx.reply("Only the **server owner** (or an authorized user) can modify the blueprint.")
            return

        blueprint = await self.bot.db.get_blueprint(ctx.guild.id)
        if not blueprint:
            await ctx.reply("No blueprint on file. Use `$design <theme>` first.")
            return

        status = await ctx.reply(f"🔧 Applying change: *\"{request}\"*…")
        await self._run_modify(ctx.channel, ctx.guild, ctx.author.id, request, status=status)

    async def _preview_embed(self, guild: discord.Guild) -> discord.Embed | None:
        """Build the full preview embed for the saved blueprint."""
        blueprint = await self.bot.db.get_blueprint(guild.id)
        if not blueprint:
            return None

        theme       = blueprint["theme"]
        style       = blueprint.get("style", "Architect")
        categories  = blueprint["categories"]
        roles       = blueprint["roles"]
        designed_by = blueprint.get("designed_by")
        designed_at = blueprint.get("designed_at")

        embed = _full_preview_embed(theme, style, categories, roles)
        if designed_by and designed_at:
            member = guild.get_member(designed_by)
            name   = member.display_name if member else f"User {designed_by}"
            date   = designed_at.strftime("%b %d, %Y") if isinstance(designed_at, datetime) else "unknown"
            embed.set_footer(text=f"Designed by {name} on {date} · `$build` to apply · `$modify` to adjust")
        return embed

    async def _run_modify(
        self,
        channel: discord.abc.Messageable,
        guild: discord.Guild,
        author_id: int,
        request: str,
        status: discord.Message | discord.InteractionMessage | None = None,
    ) -> None:
        """Apply an AI edit to the saved blueprint and show the diff.

        Shared by the `$modify` command and the Modify button (modal).
        """
        blueprint = await self.bot.db.get_blueprint(guild.id)
        if not blueprint:
            reply = "No blueprint on file. Use `$design <theme>` first."
            if status is not None:
                await status.edit(content=reply)
            else:
                await channel.send(reply)
            return

        if status is None:
            status = await channel.send(f"🔧 Applying change: *\"{request}\"*…")

        try:
            current_json = json.dumps({
                "categories": blueprint["categories"],
                "roles":      blueprint["roles"],
            })
            prompt = (
                f"Current blueprint:\n{current_json}\n\n"
                f'Modification request: "{request}"\n\nReturn the complete updated blueprint.'
            )
            raw     = await self.bot.revolver.generate(prompt=prompt, system_prompt=_MODIFY_SYSTEM)
            updated = _normalize_blueprint(json.loads(_extract_json(raw)))
            new_cats  = updated["categories"] or blueprint["categories"]
            new_roles = updated["roles"] or blueprint["roles"]
        except Exception as exc:
            logger.exception("Blueprint modification failed: %s", exc)
            await status.edit(content="⚠️ Couldn't apply that change. Try rephrasing and retry.")
            return

        diff = _compute_diff(
            {"categories": blueprint["categories"], "roles": blueprint["roles"]},
            {"categories": new_cats,                "roles": new_roles},
        )

        await self.bot.db.save_blueprint(
            guild.id,
            author_id,
            blueprint["theme"],
            blueprint.get("style", "Architect"),
            new_cats,
            new_roles,
        )

        embed = discord.Embed(
            title="✏️ Blueprint Updated",
            description=f"**Change applied:** *{request}*",
            color=discord.Color.green(),
        )
        embed.add_field(
            name="📋 What Changed",
            value=(diff[:1020] + "…") if len(diff) > 1020 else diff,
            inline=False,
        )
        embed.set_footer(text="Use the buttons below · `$build` to apply · `$modify` for more changes")
        view = self._blueprint_view(author_id, guild)
        view.message = await status.edit(content=None, embed=embed, view=view)

    # =========================================================================
    # COMMAND: build
    # =========================================================================

    @commands.command(name="build")
    @commands.guild_only()
    async def build(self, ctx: commands.Context) -> None:
        """
        Add the current blueprint to the server.
        Zero asks first: keep the old structure and add the new one, or
        replace everything with the new blueprint.
        Usage: `$build`
        """
        if not await self._is_allowed(ctx):
            await ctx.reply("Only the **server owner** (or an authorized user) can build.")
            return

        await self._send_build_prompt(ctx.channel, ctx.guild, ctx.author.id)

    async def _send_build_prompt(
        self,
        channel: discord.abc.Messageable,
        guild: discord.Guild,
        author_id: int,
    ) -> None:
        """Post the preview and the Confirm build view.

        Shared by the `$build` command and the Build button.
        """
        missing = self._missing_perms(guild)
        if missing:
            await channel.send(
                f"I need the {' and '.join(f'**{p}**' for p in missing)} permission(s) to build."
            )
            return

        blueprint = await self.bot.db.get_blueprint(guild.id)
        if not blueprint:
            await channel.send(
                "No blueprint saved yet.\n"
                "Use `$design <theme>` to design one, then build it."
            )
            return

        theme      = blueprint["theme"]
        style      = blueprint.get("style", "Architect")
        categories = blueprint["categories"]
        roles      = blueprint["roles"]

        config     = await self.bot.db.get_guild_config(guild.id)
        prior_run  = bool(config and config.get("architect_run"))
        is_partial = bool(config and config.get("partial_build", False))

        if is_partial:
            note = (
                "Your last build stopped early.\n"
                "➕ **Keep Old & Add New** — finish what is missing, delete nothing.\n"
                "🔁 **Replace Everything** — back up first, then clear and rebuild."
            )
        elif prior_run:
            note = (
                "This server already has a structure.\n"
                "➕ **Keep Old & Add New** — add only new channels and roles.\n"
                "🔁 **Replace Everything** — back up, delete all channels/categories/roles, then build this blueprint."
            )
        else:
            note = (
                "➕ **Keep Old & Add New** keeps every existing channel and role.\n"
                "🔁 **Replace Everything** backs up the server, clears it, then builds."
            )

        embed = _full_preview_embed(theme, style, categories, roles)
        embed.title       = f"🔨 Ready to Build — **{theme}** ({style})"
        embed.description = note
        view  = ConfirmBuildView(self, author_id, guild, theme, style, categories, roles)

        msg = await channel.send(embed=embed, view=view)
        view.message = msg

    # =========================================================================
    # COMMAND: wipe  (owner only)
    # =========================================================================

    @commands.command(name="wipe")
    @commands.guild_only()
    async def wipe(self, ctx: commands.Context) -> None:
        """
        Destructive full server wipe — owner only.
        Deletes ALL channels, categories, and roles (including manually created ones).
        An automatic backup is saved before anything is deleted.
        Usage: `$wipe`
        """
        if ctx.author.id != ctx.guild.owner_id:
            await ctx.reply("Only the **server owner** can run `$wipe`.")
            return

        missing = self._missing_perms(ctx.guild)
        if missing:
            await ctx.reply(f"I need the {' and '.join(f'**{p}**' for p in missing)} permission(s) to wipe.")
            return

        blueprint = await self.bot.db.get_blueprint(ctx.guild.id)
        has_bp    = blueprint is not None
        ch_c   = len([c for c in ctx.guild.channels if not isinstance(c, discord.CategoryChannel)])
        cat_c  = len(ctx.guild.categories)
        role_c = len([r for r in ctx.guild.roles if not r.is_default()])

        embed = discord.Embed(
            title="💣 Full Server Wipe",
            description=(
                f"This will **permanently delete** all **{ch_c}** channels, "
                f"**{cat_c}** categories, and **{role_c}** roles.\n\n"
                "⚠️ This includes **everything** — not just what Zero made.\n\n"
                "✅ A full backup will be saved automatically before anything is deleted."
                + (f"\n\n📐 Your **{blueprint['theme']}** blueprint is saved — `$build` after to recreate your server." if has_bp else "")
            ),
            color=discord.Color.red(),
        )
        view = ConfirmWipeView(self, ctx, has_bp)
        msg  = await ctx.send(embed=embed, view=view)
        view.message = msg

    # =========================================================================
    # COMMAND: backup
    # =========================================================================

    @commands.command(name="backup")
    @commands.guild_only()
    async def backup(self, ctx: commands.Context, *, name: str = "") -> None:
        """
        Manually snapshot the current server structure.
        Usage: `$backup` or `$backup Before the big redesign`
        """
        if not await self._is_allowed(ctx):
            await ctx.reply("Only the **server owner** (or an authorized user) can create backups.")
            return

        thinking = await ctx.reply("📸 Capturing server snapshot…")
        snapshot = await self._capture_server_snapshot(ctx.guild)

        backup_name = (
            name.strip() or
            f"Manual backup — {datetime.now(UTC).strftime('%b %d, %Y %H:%M UTC')}"
        )
        backup_id = await self.bot.db.save_backup(
            ctx.guild.id, backup_name, "manual", ctx.author.id, snapshot
        )

        cat_c = len(snapshot.get("categories", []))
        ch_c  = (
            sum(len(c.get("channels", [])) for c in snapshot.get("categories", []))
            + len(snapshot.get("uncategorized_channels", []))
        )
        role_c = len(snapshot.get("roles", []))

        embed = discord.Embed(
            title="✅ Backup Saved",
            description=f"**{backup_name}**",
            color=discord.Color.green(),
        )
        embed.add_field(
            name="Snapshot",
            value=f"**{cat_c}** categories · **{ch_c}** channels · **{role_c}** roles",
            inline=False,
        )
        if backup_id:
            embed.set_footer(text=f"ID: {backup_id} · Use `$restore` to restore anytime")
        await thinking.edit(content=None, embed=embed)

    # =========================================================================
    # COMMAND: restore  (owner only)
    # =========================================================================

    @commands.command(name="restore")
    @commands.guild_only()
    async def restore(self, ctx: commands.Context) -> None:
        """
        List saved backups and restore one. Non-destructive: recreates missing
        channels/roles without deleting existing content.
        Owner only. Usage: `$restore`
        """
        if ctx.author.id != ctx.guild.owner_id:
            await ctx.reply("Only the **server owner** can restore from a backup.")
            return

        backups = await self.bot.db.list_backups(ctx.guild.id)
        if not backups:
            await ctx.reply(
                "No backups found.\n"
                "Use `$backup` to save one. Backups are also created automatically "
                "before `$build` replacements and `$wipe`."
            )
            return

        embed = discord.Embed(
            title="🗂️ Saved Backups",
            description=(
                "Pick a backup to restore. This **recreates** the saved structure — "
                "existing channels with the same name are skipped (no deletions)."
            ),
            color=discord.Color.blurple(),
        )
        for i, bk in enumerate(backups[:5]):
            created  = bk.get("created_at")
            date_str = created.strftime("%b %d, %Y %H:%M UTC") if isinstance(created, datetime) else "Unknown"
            btype    = "🤖 Auto" if bk.get("type") == "auto" else "📋 Manual"
            embed.add_field(
                name=f"{i + 1}. {bk['name'][:50]}",
                value=f"{btype} · {date_str}",
                inline=False,
            )
        embed.set_footer(text="Showing up to 5 most recent · Older backups are pruned automatically")

        view = RestoreSelectView(self, ctx.author.id, ctx.guild, backups)
        msg  = await ctx.send(embed=embed, view=view)
        view.message = msg

    # =========================================================================
    # COMMAND: undo
    # =========================================================================

    @commands.command(name="undo")
    @commands.guild_only()
    async def undo(self, ctx: commands.Context) -> None:
        """
        Put back the newest backup (auto or manual). Non-destructive.
        Usage: `$undo`
        """
        if not await self._is_allowed(ctx):
            await ctx.reply("Only the **server owner** (or an authorized user) can undo.")
            return
        if ctx.interaction is not None:
            await ctx.defer()

        backups = await self.bot.db.list_backups(ctx.guild.id)
        if not backups:
            await ctx.reply(
                "No backups found. Use `$backup` before big changes."
            )
            return

        await self._confirm_restore(ctx.channel, ctx.guild, ctx.author.id, backups[0])

    # =========================================================================
    # COMMAND: export / import
    # =========================================================================

    @commands.command(name="export")
    @commands.guild_only()
    async def export_blueprint(self, ctx: commands.Context) -> None:
        """Download the saved blueprint as a JSON file."""
        if not await self._is_allowed(ctx):
            await ctx.reply("Only the **server owner** (or an authorized user) can export.")
            return

        blueprint = await self.bot.db.get_blueprint(ctx.guild.id)
        if not blueprint:
            await ctx.reply("No blueprint on file. Use `$design <theme>` first.")
            return

        payload = {
            "theme":      blueprint.get("theme", "Untitled"),
            "style":      blueprint.get("style", "Architect"),
            "categories": blueprint.get("categories", []),
            "roles":      blueprint.get("roles", []),
        }
        raw  = json.dumps(payload, indent=2, ensure_ascii=False)
        slug = re.sub(r"[^a-z0-9]+", "-", str(payload["theme"]).lower()).strip("-") or "blueprint"

        await ctx.reply(
            content=f"📤 Blueprint export — **{payload['theme']}** ({payload['style']})",
            file=discord.File(
                io.BytesIO(raw.encode("utf-8")),
                filename=f"zero-{slug[:40]}.json",
            ),
        )

    @commands.command(name="import")
    @commands.guild_only()
    async def import_blueprint(
        self, ctx: commands.Context, attachment: discord.Attachment
    ) -> None:
        """Load a blueprint from a JSON file. Usage: `$import` + attach the file."""
        if not await self._is_allowed(ctx):
            await ctx.reply("Only the **server owner** (or an authorized user) can import.")
            return
        if attachment.size > 1_000_000:
            await ctx.reply("That file is too big — a blueprint file is small.")
            return
        if ctx.interaction is not None:
            await ctx.defer()

        raw = (await attachment.read()).decode("utf-8", "replace")
        try:
            parsed = json.loads(_extract_json(raw))
        except Exception:
            await ctx.reply("That file is not valid JSON.")
            return

        blueprint = _normalize_blueprint(parsed)
        if not blueprint["categories"]:
            await ctx.reply("That file has no categories — nothing to import.")
            return

        meta  = parsed if isinstance(parsed, dict) else {}
        theme = str(meta.get("theme") or "Imported").strip()[:80] or "Imported"
        style = meta.get("style") if meta.get("style") in STYLE_EMOJIS else "Architect"

        await self.bot.db.save_blueprint(
            ctx.guild.id,
            ctx.author.id,
            theme,
            style,
            blueprint["categories"],
            blueprint["roles"],
        )

        embed = _blueprint_summary_embed(
            theme, style, blueprint["categories"], blueprint["roles"]
        )
        embed.description = "✅ Blueprint imported.\n\n" + (embed.description or "")
        await ctx.reply(embed=embed)

    # =========================================================================
    # Message listener
    # =========================================================================

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or not message.guild:
            return
        if message.content[:5].lower() == "zero ":
            return

        state = self.conv.get(message.author.id)
        if not state or state.channel_id != message.channel.id:
            return

        if state.phase == PHASE_DESIGN_THEME:
            await self._handle_design_theme(message, state)
        elif state.phase == PHASE_YUA_FIRST:
            await self._handle_yua_first(message, state)
        elif state.phase == PHASE_YUA_FINAL:
            await self._handle_yua_final(message, state)

    async def _handle_design_theme(self, message: discord.Message, state) -> None:
        """Handle theme text typed in response to the conversational design prompt."""
        args = message.content.strip()
        if len(args) > 120:
            await message.reply("Please keep the theme under 120 characters.")
            return
        theme, style = _parse_theme_style(args)
        if not theme:
            await message.reply("Please provide a theme, e.g. *Gaming* or *Anime Study*.")
            return
        guild = self.bot.get_guild(state.guild_id)
        if not guild:
            self.conv.end(message.author.id)
            return
        self.conv.end(message.author.id)
        await self._run_design(message.channel, guild, message.author, theme, style)

    # =========================================================================
    # Core: _run_design
    # =========================================================================

    async def _run_design(
        self,
        channel: discord.abc.Messageable,
        guild: discord.Guild,
        author: discord.Member,
        theme: str,
        style: str,
    ) -> None:
        """Call the LLM to generate a blueprint and persist it as the guild's draft."""
        emoji    = STYLE_EMOJIS.get(style, "🏗️")
        thinking = await channel.send(
            f"✨ Designing a {emoji} **{style}** blueprint for **{theme}**…"
        )
        try:
            raw  = await self.bot.revolver.generate(
                prompt=f'Server theme: "{theme}". Generate the full structure.',
                system_prompt=_structure_system(style),
            )
            data       = _normalize_blueprint(json.loads(_extract_json(raw)))
            categories = data["categories"]
            roles      = data["roles"]
        except Exception as exc:
            logger.exception("Blueprint generation failed: %s", exc)
            await thinking.edit(content="⚠️ Trouble generating a blueprint. Please try again.")
            return

        if not categories:
            await thinking.edit(content="⚠️ The AI returned an empty structure. Please try again.")
            return

        await self.bot.db.save_blueprint(guild.id, author.id, theme, style, categories, roles)
        embed = _blueprint_summary_embed(theme, style, categories, roles)
        embed.description = (embed.description or "") + "\n\nUse the buttons below, or `$preview` · `$modify` · `$build`."
        view = self._blueprint_view(author.id, guild)
        view.message = await thinking.edit(content=None, embed=embed, view=view)

    # =========================================================================
    # Core: _execute_full_build
    # =========================================================================

    async def _execute_full_build(
        self,
        channel: discord.abc.Messageable,
        guild: discord.Guild,
        theme: str,
        style: str,
        categories: list[dict],
        roles: list[dict],
        author_id: int,
        progress_msg: discord.Message,
        replace: bool = False,
    ) -> None:
        """
        Apply a blueprint to Discord.

        replace=False → additive: existing channels and roles are kept.
        replace=True  → back up the server, delete every channel/category/role
                        (except #zero-control), then create the blueprint.

        Partial-failure contract
        ------------------------
        role_failures + cat_failures == 0  → full success.
          - mark_architect_run(partial=False)
          - clear_blueprint()
          - show final summary + Yua pitch

        role_failures + cat_failures > 0   → partial build.
          - mark_architect_run(partial=True)   ← IDs of what WAS created saved
          - blueprint is NOT cleared           ← user can retry with `$build`
          - show partial summary with counts
        """
        total_roles    = len(roles)
        total_cats     = len(categories)
        total_channels = sum(len(c.get("channels", [])) for c in categories)

        async def safe_edit(content: str | None = None, embed: discord.Embed | None = None, view=None) -> None:
            """Edit the progress message; ignore 403/404 so a lost channel cannot kill the build."""
            try:
                await progress_msg.edit(content=content, embed=embed, view=view)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
                logger.warning("Build progress edit skipped: %s", exc)

        def _progress(cats_done: int, chs_done: int, roles_done: int) -> str:
            return (
                f"🔨 Building **{theme}** ({style})…\n"
                f"> 🎭 Roles: **{roles_done}/{total_roles}**  "
                f"📁 Categories: **{cats_done}/{total_cats}**  "
                f"# Channels: **{chs_done}/{total_channels}**"
            )

        report: discord.abc.Messageable = channel

        # ── Step 1: Replace mode — back up first, then clear the server ────
        if replace:
            await safe_edit(content="📸 Saving auto-backup before replacing…")
            snap_data = await self._capture_server_snapshot(guild)
            await self.bot.db.save_backup(
                guild.id,
                f"Auto-backup before {theme} rebuild — {datetime.now(UTC).strftime('%b %d %H:%M UTC')}",
                "auto",
                author_id,
                snap_data,
            )
            control_id = await self.bot.db.get_control_channel_id(guild.id)
            control = guild.get_channel(control_id) if control_id else None
            if isinstance(control, discord.TextChannel):
                # The channel that holds this message is about to be deleted.
                progress_msg = await control.send("🔁 Replacing the server structure…")
                report = control
            await safe_edit(content="🗑️ Removing the old structure…")
            await self._strip_guild_structure(
                guild,
                progress=safe_edit,
                reason="Zero: replacing the server for a new build",
                control_id=control_id,
            )

        # ── Step 2: Create roles (skip names that already exist) ──────────
        created_role_ids: list[int] = []
        role_failures = 0
        skipped_roles: list[str] = []
        existing_role_names = {r.name.lower() for r in guild.roles}
        for i, role_data in enumerate(roles):
            await safe_edit(content=_progress(0, 0, i))
            role_name = str(role_data.get("name", "")).strip()
            if not role_name:
                continue
            if role_name.lower() in existing_role_names:
                skipped_roles.append(role_name)
                continue
            role_id = await self._create_role(guild, role_data)
            if role_id:
                created_role_ids.append(role_id)
                existing_role_names.add(role_name.lower())
            else:
                role_failures += 1
            await asyncio.sleep(0.3)

        # ── Step 3: Create categories + channels ───────────────────────────
        created_category_ids: list[int] = []
        created_channel_ids:  list[int] = []
        channels_done = 0
        cat_failures  = 0
        channel_failures = 0
        skipped_channels: list[str] = []
        skipped_categories: list[str] = []

        for i, cat_data in enumerate(categories):
            if not isinstance(cat_data, dict):
                continue
            await safe_edit(content=_progress(i, channels_done, len(created_role_ids)))
            cat_id, ch_ids, ch_failures, skipped, reused = await self._create_category_with_channels(guild, cat_data)
            if cat_id:
                created_category_ids.append(cat_id)
            elif reused:
                skipped_categories.append(str(cat_data.get("name", "")))
            else:
                cat_failures += 1
            created_channel_ids.extend(ch_ids)
            channels_done += len(ch_ids)
            channel_failures += ch_failures
            skipped_channels.extend(skipped)
            await asyncio.sleep(0.5)

        # ── Step 4: Partial vs full success ───────────────────────────────
        is_partial = (role_failures > 0 or cat_failures > 0 or channel_failures > 0)

        await self.bot.db.mark_architect_run(
            guild.id,
            theme,
            created_category_ids=created_category_ids,
            created_channel_ids=created_channel_ids,
            created_role_ids=created_role_ids,
            partial=is_partial,
        )

        if is_partial:
            # Blueprint stays intact — user retries with `$build`
            embed = discord.Embed(
                title="⚠️ Partial Build",
                description=(
                    f"The build was interrupted — **{role_failures}** role(s), "
                    f"**{cat_failures}** category/categories, and "
                    f"**{channel_failures}** channel(s) failed to create "
                    f"(likely a permission or rate-limit issue).\n\n"
                    f"**Created so far:** "
                    f"{len(created_category_ids)}/{total_cats} categories · "
                    f"{len(created_channel_ids)} channels · "
                    f"{len(created_role_ids)}/{total_roles} roles\n\n"
                    f"Your **{theme}** blueprint is still saved. "
                    f"Run `$build` again — Zero will clean up the partial structure "
                    f"and rebuild from scratch."
                ),
                color=discord.Color.orange(),
            )
            _add_skipped_field(embed, skipped_channels, skipped_roles, skipped_categories)
            await safe_edit(content=None, embed=embed, view=None)
            return

        # ── Step 5: Full success ───────────────────────────────────────────
        await self.bot.db.clear_blueprint(guild.id)

        tree = _channel_tree(categories)
        if len(tree) > 3900:
            tree = tree[:3897] + "…"

        embed = discord.Embed(
            title=f"✅ Your **{theme}** Server is Ready!",
            description=tree,
            color=discord.Color.green(),
        )
        embed.add_field(
            name="📊 Summary",
            value=(
                f"**{len(created_category_ids)}** categories · "
                f"**{len(created_channel_ids)}** channels · "
                f"**{len(created_role_ids)}** roles created"
            ),
            inline=False,
        )
        if skipped_channels or skipped_categories:
            skipped_bits = [f"📁 `{name}`" for name in skipped_categories[:5]]
            skipped_bits += [f"`{name}`" for name in skipped_channels[:10]]
            skipped_str = ", ".join(skipped_bits)
            total_skipped = len(skipped_channels) + len(skipped_categories)
            if total_skipped > len(skipped_bits):
                skipped_str += f" …and {total_skipped - len(skipped_bits)} more"
            embed.add_field(
                name="⏭️ Skipped (name collision)",
                value=skipped_str[:1020],
                inline=False,
            )
        if roles:
            rnames = ", ".join(f"`{r.get('name', 'Role')}`" for r in roles if isinstance(r, dict))
            if len(rnames) > 1020:
                rnames = rnames[:1017] + "…"
            embed.add_field(name="🎭 Roles", value=rnames, inline=False)
        embed.set_footer(text=f"Style: {style} · Generated by Zero × Revolver LLM · Saved to MongoDB")
        await safe_edit(content=None, embed=embed, view=None)

        # Yua pitch — only on full success
        self.conv.start(
            author_id,
            PHASE_YUA_FIRST,
            theme=theme,
            channel_id=report.id,
            guild_id=guild.id,
        )
        await asyncio.sleep(1.5)
        try:
            await self._send_bot_suggestions(report, theme)
        except (discord.HTTPException, discord.Forbidden) as exc:
            logger.warning("Could not send bot suggestions: %s", exc)

    # =========================================================================
    # Core: _strip_guild_structure  (used by $wipe and replace-mode build)
    # =========================================================================

    async def _strip_guild_structure(
        self,
        guild: discord.Guild,
        progress=None,
        reason: str = "Zero: clearing the server",
        control_id: int | None = None,
    ) -> None:
        """Delete every role, channel and category.

        Keeps @everyone, bot/integration roles, and the private #zero-control
        channel (with the category that holds it).
        """
        if control_id is None:
            control_id = await self.bot.db.get_control_channel_id(guild.id)

        async def note(text: str) -> None:
            if progress is None:
                return
            try:
                await progress(content=text)
            except TypeError:
                await progress(text)

        await note("🗑️ Removing roles…")
        for role in list(guild.roles):
            if role.is_default() or role.managed:
                continue
            try:
                await role.delete(reason=reason)
                await asyncio.sleep(0.3)
            except (discord.Forbidden, discord.NotFound):
                pass
            except Exception as exc:
                logger.warning("Strip: could not delete role %s: %s", role.id, exc)

        await note("🗑️ Removing channels…")
        for ch in list(guild.channels):
            if isinstance(ch, discord.CategoryChannel):
                continue
            if control_id and ch.id == control_id:
                continue
            try:
                await ch.delete(reason=reason)
                await asyncio.sleep(0.3)
            except (discord.Forbidden, discord.NotFound):
                pass
            except Exception as exc:
                logger.warning("Strip: could not delete channel %s: %s", ch.id, exc)

        for cat in list(guild.categories):
            if control_id and any(getattr(c, "id", None) == control_id for c in cat.channels):
                continue
            try:
                await cat.delete(reason=reason)
                await asyncio.sleep(0.3)
            except (discord.Forbidden, discord.NotFound):
                pass
            except Exception as exc:
                logger.warning("Strip: could not delete category %s: %s", cat.id, exc)

    # =========================================================================
    # Core: _execute_wipe
    # =========================================================================

    async def _execute_wipe(
        self,
        channel: discord.abc.Messageable,
        guild: discord.Guild,
        author_id: int,
        has_blueprint: bool,
        progress_msg: discord.Message,
    ) -> None:
        """Delete ALL channels, categories, and roles (except @everyone and managed roles)."""

        async def safe_edit(content: str | None = None, embed: discord.Embed | None = None, view=None) -> None:
            """Safely edit progress message, ignoring 404/Forbidden errors."""
            try:
                await progress_msg.edit(content=content, embed=embed, view=view)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass

        backup_id = ""

        # Always reset architect record in finally
        try:
            await safe_edit(content="📸 Saving full backup before wipe…")
            snapshot  = await self._capture_server_snapshot(guild)
            backup_id = await self.bot.db.save_backup(
                guild.id,
                f"Auto-backup before wipe — {datetime.now(UTC).strftime('%b %d %H:%M UTC')}",
                "auto",
                author_id,
                snapshot,
            )

            await self._strip_guild_structure(
                guild,
                progress=safe_edit,
                reason="Zero: server wipe",
            )

        finally:
            # Clear the architect record since everything is gone
            await self.bot.db.upsert_guild_config(
                guild.id,
                architect_run=False,
                partial_build=False,
                created_category_ids=[],
                created_channel_ids=[],
                created_role_ids=[],
            )

        # Send final result to the original channel (may be different from progress_msg channel)
        embed = discord.Embed(
            title="🧹 Server Wiped",
            description=(
                "All channels, categories, and roles have been removed.\n\n"
                "✅ Full backup saved automatically."
                + (
                    "\n\nYour blueprint is still saved — run `$build` to rebuild your server!"
                    if has_blueprint else
                    "\n\nUse `$design <theme>` to plan a new structure, then `$build` to create it."
                )
            ),
            color=discord.Color.blurple(),
        )
        if backup_id:
            embed.set_footer(text=f"Backup ID: {backup_id} · Use `$restore` to recover at any time")

        # The wipe deletes the channel holding the progress message, so try that
        # first, then the command channel, then the private channel that survives.
        try:
            await progress_msg.edit(content=None, embed=embed, view=None)
            return
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass
        try:
            await channel.send(embed=embed)
            return
        except Exception:
            pass
        try:
            control_id = await self.bot.db.get_control_channel_id(guild.id)
            control = guild.get_channel(control_id) if control_id else None
            if isinstance(control, discord.TextChannel):
                await control.send(embed=embed)
        except Exception as exc:
            logger.warning("Could not report wipe result: %s", exc)

    # =========================================================================
    # Core: _confirm_restore (called from RestoreSelectView button callback)
    # =========================================================================

    async def _confirm_restore(
        self,
        channel: discord.abc.Messageable,
        guild: discord.Guild,
        author_id: int,
        backup: dict,
    ) -> None:
        """Show a preview of the selected backup and prompt for final confirmation."""
        full_backup = await self.bot.db.get_backup(guild.id, backup["backup_id"])
        if not full_backup:
            await channel.send("⚠️ That backup couldn't be loaded — it may have been pruned.")
            return

        snap     = full_backup["snapshot"]
        cats     = snap.get("categories", [])
        roles    = snap.get("roles", [])

        embed = discord.Embed(
            title=f"🔁 Restore: **{backup['name'][:60]}**",
            description=(
                "This will **recreate** the saved structure. "
                "Channels and roles that already exist with the same name are skipped — "
                "nothing is deleted."
            ),
            color=discord.Color.blurple(),
        )
        cat_lines = [f"**{c['name']}** ({len(c.get('channels', []))} channels)" for c in cats[:8]]
        if len(cats) > 8:
            cat_lines.append(f"*…and {len(cats) - 8} more*")
        embed.add_field(
            name=f"📁 {len(cats)} Categories",
            value="\n".join(cat_lines) or "None",
            inline=False,
        )
        role_names = ", ".join(f"`{r['name']}`" for r in roles[:12])
        embed.add_field(name=f"🎭 {len(roles)} Roles", value=role_names or "None", inline=False)

        view = ConfirmRestoreView(self, author_id, guild, backup)
        msg  = await channel.send(embed=embed, view=view)
        view.message = msg

    # =========================================================================
    # Core: _restore_from_snapshot
    # =========================================================================

    async def _restore_from_snapshot(
        self,
        guild: discord.Guild,
        snapshot: dict,
        progress_msg: discord.Message,
    ) -> None:
        """Recreate categories, channels, and roles from a snapshot (non-destructive)."""
        cats   = snapshot.get("categories", [])
        roles  = snapshot.get("roles", [])
        uncat  = snapshot.get("uncategorized_channels", [])

        created = {"cats": 0, "channels": 0, "roles": 0}
        skipped = {"cats": 0, "channels": 0, "roles": 0}

        existing_names = {c.name.lower() for c in guild.channels}
        existing_roles = {r.name.lower() for r in guild.roles}
        existing_cats = {c.name.lower(): c for c in guild.categories}

        async def safe_edit(content: str | None = None, embed: discord.Embed | None = None) -> None:
            """Progress edits must never stop a restore (the message can be deleted)."""
            try:
                await progress_msg.edit(content=content, embed=embed, view=None)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
                logger.warning("Restore progress edit skipped: %s", exc)

        # Roles first
        for role_data in roles:
            await safe_edit(
                content=f"🔁 Restoring roles… {created['roles']}/{len(roles)}"
            )
            if role_data["name"].lower() in existing_roles:
                skipped["roles"] += 1
                continue
            try:
                await guild.create_role(
                    name=role_data["name"],
                    color=discord.Color(role_data.get("color", 0)),
                    hoist=role_data.get("hoist", False),
                    permissions=discord.Permissions(role_data.get("permissions", 0)),
                    reason="Zero: restore from backup",
                )
                created["roles"] += 1
                existing_roles.add(role_data["name"].lower())
                await asyncio.sleep(0.3)
            except Exception as exc:
                logger.warning("Restore: failed to create role %s: %s", role_data["name"], exc)

        # Categories and their channels
        for cat_data in cats:
            await safe_edit(
                content=(
                    f"🔁 Restoring categories… {created['cats']}/{len(cats)} · "
                    f"channels {created['channels']}"
                )
            )
            cat_key = str(cat_data.get("name", "")).lower()
            cat_obj = existing_cats.get(cat_key)
            if cat_obj is not None:
                skipped["cats"] += 1
            else:
                try:
                    cat_obj = await guild.create_category(cat_data["name"], reason="Zero: restore from backup")
                    existing_names.add(cat_key)
                    existing_cats[cat_key] = cat_obj
                    created["cats"] += 1

                    await asyncio.sleep(0.4)
                except Exception as exc:
                    logger.warning("Restore: failed to create category %s: %s", cat_data["name"], exc)
                    cat_obj = None

            for ch in cat_data.get("channels", []):
                if ch["name"].lower() in existing_names:
                    skipped["channels"] += 1
                    continue
                try:
                    if ch.get("type") == "voice":
                        await guild.create_voice_channel(ch["name"], category=cat_obj, reason="Zero: restore")
                    else:
                        await guild.create_text_channel(
                            ch["name"], category=cat_obj,
                            topic=ch.get("topic") or "",
                            reason="Zero: restore",
                        )
                    created["channels"] += 1
                    existing_names.add(ch["name"].lower())
                    await asyncio.sleep(0.4)
                except Exception as exc:
                    logger.warning("Restore: failed to create channel %s: %s", ch["name"], exc)

        # Uncategorized channels
        for ch in uncat:
            if ch["name"].lower() in existing_names:
                skipped["channels"] += 1
                continue
            try:
                if ch.get("type") == "voice":
                    await guild.create_voice_channel(ch["name"], reason="Zero: restore")
                else:
                    await guild.create_text_channel(ch["name"], topic=ch.get("topic") or "", reason="Zero: restore")
                created["channels"] += 1
                existing_names.add(ch["name"].lower())
                await asyncio.sleep(0.4)
            except Exception as exc:
                logger.warning("Restore: failed to create uncategorized channel %s: %s", ch["name"], exc)

        embed = discord.Embed(
            title="✅ Restore Complete",
            description=(
                f"**Created:** {created['cats']} categories · "
                f"{created['channels']} channels · {created['roles']} roles\n"
                f"**Skipped (already existed):** {skipped['cats']} categories · "
                f"{skipped['channels']} channels · {skipped['roles']} roles"
            ),
            color=discord.Color.green(),
        )
        await safe_edit(content=None, embed=embed)

    # =========================================================================
    # Snapshot capture
    # =========================================================================

    async def _capture_server_snapshot(self, guild: discord.Guild) -> dict:
        """Capture the full current server structure for backup/restore."""
        cats = []
        for cat in guild.categories:
            channels = []
            for ch in cat.channels:
                channels.append({
                    "id":       ch.id,
                    "name":     ch.name,
                    "type":     "voice" if isinstance(ch, discord.VoiceChannel) else "text",
                    "position": ch.position,
                    "topic":    getattr(ch, "topic", None),
                })
            cats.append({"id": cat.id, "name": cat.name, "position": cat.position, "channels": channels})

        uncat = []
        for ch in guild.channels:
            if ch.category is None and not isinstance(ch, discord.CategoryChannel):
                uncat.append({
                    "id":       ch.id,
                    "name":     ch.name,
                    "type":     "voice" if isinstance(ch, discord.VoiceChannel) else "text",
                    "position": ch.position,
                    "topic":    getattr(ch, "topic", None),
                })

        roles = []
        for role in guild.roles:
            if role.is_default() or role.managed:
                continue
            roles.append({
                "id":          role.id,
                "name":        role.name,
                "color":       role.color.value,
                "hoist":       role.hoist,
                "position":    role.position,
                "permissions": role.permissions.value,
            })

        return {"categories": cats, "uncategorized_channels": uncat, "roles": roles}

    # =========================================================================
    # Delete Zero's previously created resources (for reset before rebuild)
    # =========================================================================

    async def _delete_snapshot(self, guild: discord.Guild, snapshot: dict) -> None:
        """Delete only channels, categories, and roles Zero originally created."""
        control_id = await self.bot.db.get_control_channel_id(guild.id)
        for ch_id in snapshot.get("created_channel_ids", []):
            obj = guild.get_channel(ch_id)
            if obj and ch_id != control_id:
                try:
                    await obj.delete(reason="Zero: replacing previous setup")
                    await asyncio.sleep(0.3)
                except (discord.NotFound, discord.Forbidden):
                    pass
                except Exception as exc:
                    logger.warning("Could not delete channel %s: %s", ch_id, exc)

        for cat_id in snapshot.get("created_category_ids", []):
            obj = guild.get_channel(cat_id)
            if obj:
                try:
                    await obj.delete(reason="Zero: replacing previous setup")
                    await asyncio.sleep(0.3)
                except (discord.NotFound, discord.Forbidden):
                    pass
                except Exception as exc:
                    logger.warning("Could not delete category %s: %s", cat_id, exc)

        for role_id in snapshot.get("created_role_ids", []):
            role = guild.get_role(role_id)
            if role:
                try:
                    await role.delete(reason="Zero: replacing previous setup")
                    await asyncio.sleep(0.3)
                except (discord.NotFound, discord.Forbidden):
                    pass
                except Exception as exc:
                    logger.warning("Could not delete role %s: %s", role_id, exc)

    # =========================================================================
    # Individual creation helpers
    # =========================================================================

    async def _create_role(self, guild: discord.Guild, role_data: dict) -> int | None:
        """Create a single role. Returns the role ID on success, None on failure."""
        name  = role_data.get("name", "Member")
        color = _parse_color(role_data.get("color", "5865F2"))
        hoist = bool(role_data.get("hoist", False))
        raw_perms = role_data.get("permissions", 0)
        try:
            perms = discord.Permissions(int(raw_perms))
        except (TypeError, ValueError):
            perms = discord.Permissions(0)
        try:
            role = await guild.create_role(name=name, color=color, hoist=hoist, permissions=perms, reason="Zero: server setup")
            logger.info("Created role: %s (%s)", name, role.id)
            return role.id
        except discord.Forbidden:
            logger.error("No permission to create role: %s", name)
            return None
        except discord.HTTPException as exc:
            if exc.status == 429:
                logger.warning("Rate limited on role %s — retrying in 2s", name)
                await asyncio.sleep(2)
                try:
                    role = await guild.create_role(name=name, color=color, hoist=hoist, permissions=perms, reason="Zero: server setup")
                    return role.id
                except Exception as re:
                    logger.error("Role retry failed for %s: %s", name, re)
                    return None
            logger.error("Failed to create role %s: %s", name, exc)
            return None
        except Exception as exc:
            logger.error("Unexpected error creating role %s: %s", name, exc)
            return None

    async def _create_category_with_channels(
        self, guild: discord.Guild, cat_data: dict
    ) -> tuple[int | None, list[int], int, list[str], bool]:
        """Create the category (or reuse it) and its child channels.

        Returns (category_id, [channel_ids], channel_failures, skipped_channel_names, reused).
        `reused` is True when that category name already exists, so a build adds
        channels to it instead of making a duplicate category.
        """
        cat_name    = cat_data.get("name", "Unnamed")
        channel_ids: list[int] = []
        channel_failures = 0
        skipped_channels: list[str] = []

        existing_cat = next(
            (c for c in guild.categories if c.name.lower() == str(cat_name).lower()),
            None,
        )
        if existing_cat is not None:
            logger.info("Reusing existing category: %s", cat_name)
            category = existing_cat
        else:
            try:
                category = await guild.create_category(cat_name, reason="Zero: server setup")
                await asyncio.sleep(0.5)
            except discord.Forbidden:
                logger.error("No permission to create category: %s", cat_name)
                return None, [], 0, [], False
            except discord.HTTPException as exc:
                if exc.status == 429:
                    logger.warning("Rate limited on category %s — retrying in 2s", cat_name)
                    await asyncio.sleep(2)
                    try:
                        category = await guild.create_category(cat_name, reason="Zero: server setup")
                    except Exception as re:
                        logger.error("Category retry failed for %s: %s", cat_name, re)
                        return None, [], 0, [], False
                else:
                    logger.error("Failed to create category %s: %s", cat_name, exc)
                    return None, [], 0, [], False
            except Exception as exc:
                logger.error("Unexpected error creating category %s: %s", cat_name, exc)
                return None, [], 0, [], False

        existing = {c.name.lower() for c in guild.channels}
        for ch in cat_data.get("channels", []):
            ch_name = ch.get("name", "channel")
            ch_type = ch.get("type", "text")
            if ch_name.lower() in existing:
                skipped_channels.append(ch_name)
                continue
            try:
                if ch_type == "voice":
                    ch_obj = await guild.create_voice_channel(ch_name, category=category, reason="Zero: server setup")
                else:
                    ch_obj = await guild.create_text_channel(ch_name, category=category, reason="Zero: server setup")
                channel_ids.append(ch_obj.id)
                existing.add(ch_name.lower())
                await asyncio.sleep(0.4)
            except discord.Forbidden:
                logger.error("No permission to create channel: %s", ch_name)
                channel_failures += 1
            except discord.HTTPException as exc:
                if exc.status == 429:
                    logger.warning("Rate limited on channel %s — retrying in 2s", ch_name)
                    await asyncio.sleep(2)
                    try:
                        if ch_type == "voice":
                            ch_obj = await guild.create_voice_channel(ch_name, category=category, reason="Zero: server setup")
                        else:
                            ch_obj = await guild.create_text_channel(ch_name, category=category, reason="Zero: server setup")
                        channel_ids.append(ch_obj.id)
                        existing.add(ch_name.lower())
                    except Exception as re:
                        logger.error("Channel retry failed for %s: %s", ch_name, re)
                        channel_failures += 1
                else:
                    logger.error("Failed to create channel %s: %s", ch_name, exc)
                    channel_failures += 1
            except Exception as exc:
                logger.error("Unexpected error creating channel %s: %s", ch_name, exc)
                channel_failures += 1

        return (
            category.id if existing_cat is None else None,
            channel_ids,
            channel_failures,
            skipped_channels,
            existing_cat is not None,
        )

    # =========================================================================
    # Yua flow (unchanged from original)
    # =========================================================================

    async def _handle_yua_first(self, message: discord.Message, state) -> None:
        text = message.content.strip()
        if _positive(text):
            await self._send_yua_accepted(message.channel)
            self.conv.end(message.author.id)
        elif _negative(text):
            embed = discord.Embed(
                title="😊 Are you sure?",
                description=(
                    "I totally understand! But **Yua** is different — she actively engages members, "
                    "starts conversations, and keeps the server alive even during the quiet hours.\n\n"
                    "Servers with Yua retain members longer. It's a small addition with a huge impact. 💫\n\n"
                    "**Would you like to reconsider? (yes / no)**"
                ),
                color=discord.Color.orange(),
            )
            await message.channel.send(embed=embed)
            self.conv.advance(message.author.id, PHASE_YUA_FINAL)
        else:
            await message.reply("Please reply with **yes** or **no** about adding Yua. 😊")

    async def _handle_yua_final(self, message: discord.Message, state) -> None:
        if _positive(message.content.strip()):
            await self._send_yua_accepted(message.channel)
        else:
            embed = discord.Embed(
                title="🎉 Your server is all set!",
                description=(
                    "Understood — no Yua for now! Your server structure is live and ready.\n\n"
                    "If you change your mind, `$setup Yua` and I'll set her up. "
                    "Good luck with your community! 🚀"
                ),
                color=discord.Color.blurple(),
            )
            await message.channel.send(embed=embed)
        self.conv.end(message.author.id)

    async def _send_bot_suggestions(self, channel: discord.abc.Messageable, theme: str) -> None:
        try:
            raw  = await self.bot.revolver.generate(prompt=f'Discord server theme: "{theme}"', system_prompt=_BOTS_SYSTEM)
            bots = json.loads(_extract_json(raw))
            if isinstance(bots, dict):
                bots = next((v for v in bots.values() if isinstance(v, list)), [])
            if not isinstance(bots, list):
                bots = []
            bots = [b for b in bots if isinstance(b, dict)]
        except Exception:
            bots = []

        embed = discord.Embed(title="🤖 Recommended Bots for Your Server", color=discord.Color.blurple())
        for b in bots[:2]:
            embed.add_field(name=f"• {b.get('name', 'Bot')}", value=b.get("purpose", "A great addition."), inline=False)
        embed.add_field(
            name="⭐ Yua  ← *My #1 Recommendation*",
            value=(
                "Yua is the **soul** of a server. She keeps conversations flowing, "
                "makes sure no one ever feels lonely, and keeps the server active even in the quiet hours.\n\n"
                "> *\"Yua is highly recommended so that no one ever feels lonely here and the server stays active!\"*\n\n"
                "Servers with Yua retain members longer and feel far more alive. She's not just a bot — she's your community's best friend. 💕"
            ),
            inline=False,
        )
        embed.set_footer(text="Would you like to add Yua? Reply yes or no.")
        await channel.send(embed=embed)

    async def _send_yua_accepted(self, channel: discord.abc.Messageable) -> None:
        embed = discord.Embed(
            title="💕 Amazing choice!",
            description=(
                "Yua will make your server come alive!\n\n"
                "1. Find **Yua** on top.gg or ask the Yua community for the invite link.\n"
                "2. Invite her with the standard bot invite.\n"
                "3. Run `$setup Yua` — I'll create a `#yua-chat` channel for her.\n\n"
                "Your community is going to love her. 🎉"
            ),
            color=discord.Color.green(),
        )
        await channel.send(embed=embed)


async def setup(bot: commands.Bot) -> None:
    conv: ConversationManager = bot.conv_manager  # type: ignore[attr-defined]
    await bot.add_cog(ServerArchitect(bot, conv))
