"""Server logging cog: /logging hybrid commands and 9 event-category listeners."""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone

import discord
from discord.ext import commands

from tsukina.core.checks import guild_only, require_level
from tsukina.core.cooldowns import scoped_cooldown
from tsukina.core.permissions import AccessLevel
from tsukina.services.logging_service import (
    CATEGORY_LABELS,
    LOG_CATEGORIES,
    LoggingService,
    normalize_category,
)
from tsukina.ui.embeds import (
    CYBER_VOID_ACCENT,
    CYBER_VOID_ERROR,
    CYBER_VOID_PRIMARY,
    CYBER_VOID_SUCCESS,
    CYBER_VOID_WARNING,
    add_safe_field,
    cyber_embed,
    error_embed,
    success_embed,
    truncate_field_value,
)
from tsukina.ui.views import ConfirmActionView

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _edit_transition_digest(before_content: str | None, after_content: str | None) -> str:
    """Return a deterministic short digest for a message edit transition."""
    payload = f"{before_content or ''}\0{after_content or ''}".encode("utf-8", errors="replace")
    return hashlib.blake2b(payload, digest_size=8).hexdigest()


async def _safe_edit_message(message: discord.Message, *, embed: discord.Embed) -> None:
    """Edit a confirmation message safely without masking unrelated exceptions."""
    try:
        await message.edit(embed=embed, view=None)
    except discord.NotFound:
        logger.debug("Logging reset confirmation message was already deleted or expired.")
    except discord.HTTPException as exc:
        logger.warning("Failed to update logging reset confirmation message: %s", exc)


def _format_user(user: discord.abc.User) -> str:
    return f"{user.mention} (`{user.id}`)"


def _channel_label(guild: discord.Guild, channel_id: int | None, fallback_id: int | None = None) -> str:
    if channel_id is not None:
        return f"<#{channel_id}>"
    if fallback_id is not None:
        return f"<#{fallback_id}> *(default)*"
    return "`Not set`"


class Logging(commands.Cog):
    """Server event logging configuration and Discord audit event listeners."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.service = LoggingService(bot.db)  # type: ignore[attr-defined]

    # ------------------------------------------------------------------
    # Moderation Hook
    # ------------------------------------------------------------------

    async def log_moderation_action(
        self,
        guild: discord.Guild,
        *,
        case_id: int | None,
        action: str,
        moderator_id: int,
        target_id: int,
        reason: str,
        duration_seconds: int | None = None,
    ) -> bool:
        """Dispatch a moderation case embed to the configured moderation log channel."""
        case_label = f"Case #{case_id}" if case_id is not None else "Unrecorded Case"
        embed = cyber_embed(
            f"Moderation — {action.upper()} ({case_label})",
            f"**Moderator:** <@{moderator_id}> (`{moderator_id}`)\n"
            f"**Target:** <@{target_id}> (`{target_id}`)\n"
            f"**Reason:** {truncate_field_value(reason)}",
            color=CYBER_VOID_WARNING,
        )
        if duration_seconds is not None:
            add_safe_field(embed, "Duration", f"`{duration_seconds}s`", inline=True)
        embed.timestamp = _utc_now()
        dedup = f"mod:{case_id}:{action}:{target_id}" if case_id is not None else None
        return await self.service.dispatch_log(guild, "moderation", embed, dedup_key=dedup)

    # ------------------------------------------------------------------
    # Event Listeners (9 Categories)
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        if after.guild is None or after.author.bot or after.webhook_id is not None:
            return
        if before.content == after.content:
            return
        before_text = truncate_field_value(before.content or "*(empty / unavailable)*")
        after_text = truncate_field_value(after.content or "*(empty / unavailable)*")
        embed = cyber_embed(
            "Message Edited",
            f"**Author:** {_format_user(after.author)}\n"
            f"**Channel:** {after.channel.mention}",
            color=CYBER_VOID_ACCENT,
        )
        add_safe_field(embed, "Before", before_text, inline=False)
        add_safe_field(embed, "After", after_text, inline=False)
        if after.jump_url:
            add_safe_field(embed, "Jump", f"[Go to message]({after.jump_url})", inline=True)
        embed.timestamp = _utc_now()
        await self.service.dispatch_log(
            after.guild,
            "message_edit",
            embed,
            dedup_key=f"edit:{after.id}:{_edit_transition_digest(before.content, after.content)}",
        )

    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot or message.webhook_id is not None:
            return
        embed = cyber_embed(
            "Message Deleted",
            f"**Author:** {_format_user(message.author)}\n"
            f"**Channel:** {message.channel.mention}",
            color=CYBER_VOID_ERROR,
        )
        if message.content:
            add_safe_field(embed, "Content", truncate_field_value(message.content), inline=False)
        if message.attachments:
            add_safe_field(embed, "Attachments", f"`{len(message.attachments)}` file(s)", inline=True)
        embed.timestamp = _utc_now()
        await self.service.dispatch_log(
            message.guild,
            "message_delete",
            embed,
            dedup_key=f"del:{message.id}",
        )

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot:
            return
        embed = cyber_embed(
            "Member Joined",
            f"**Member:** {_format_user(member)}\n"
            f"**Total Members:** `{member.guild.member_count}`",
            color=CYBER_VOID_SUCCESS,
        )
        if member.created_at is not None:
            add_safe_field(embed, "Account Created", f"<t:{int(member.created_at.timestamp())}:R>", inline=True)
        embed.timestamp = _utc_now()
        await self.service.dispatch_log(member.guild, "member_join", embed)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        if member.bot:
            return
        embed = cyber_embed(
            "Member Left",
            f"**Member:** {_format_user(member)}\n"
            f"**Total Members:** `{member.guild.member_count}`",
            color=CYBER_VOID_WARNING,
        )
        embed.timestamp = _utc_now()
        await self.service.dispatch_log(member.guild, "member_leave", embed)

    @commands.Cog.listener()
    async def on_member_ban(self, guild: discord.Guild, user: discord.User | discord.Member) -> None:
        embed = cyber_embed(
            "Member Banned",
            f"**User:** {_format_user(user)}",
            color=CYBER_VOID_ERROR,
        )
        embed.timestamp = _utc_now()
        await self.service.dispatch_log(guild, "member_ban", embed)

    @commands.Cog.listener()
    async def on_member_unban(self, guild: discord.Guild, user: discord.User) -> None:
        embed = cyber_embed(
            "Member Unbanned",
            f"**User:** {_format_user(user)}",
            color=CYBER_VOID_SUCCESS,
        )
        embed.timestamp = _utc_now()
        await self.service.dispatch_log(guild, "member_ban", embed)

    @commands.Cog.listener()
    async def on_guild_role_create(self, role: discord.Role) -> None:
        embed = cyber_embed(
            "Role Created",
            f"**Role:** {role.mention} (`{role.name}` / `{role.id}`)",
            color=CYBER_VOID_SUCCESS,
        )
        embed.timestamp = _utc_now()
        await self.service.dispatch_log(role.guild, "role", embed, dedup_key=f"role_create:{role.id}")

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role) -> None:
        embed = cyber_embed(
            "Role Deleted",
            f"**Role:** `{role.name}` (`{role.id}`)",
            color=CYBER_VOID_ERROR,
        )
        embed.timestamp = _utc_now()
        await self.service.dispatch_log(role.guild, "role", embed, dedup_key=f"role_delete:{role.id}")

    @commands.Cog.listener()
    async def on_guild_role_update(self, before: discord.Role, after: discord.Role) -> None:
        changes: list[str] = []
        if before.name != after.name:
            changes.append(f"**Name:** `{before.name}` → `{after.name}`")
        if before.color != after.color:
            changes.append(f"**Color:** `{before.color}` → `{after.color}`")
        if before.permissions != after.permissions:
            changes.append("**Permissions:** updated")
        if before.hoist != after.hoist:
            changes.append(f"**Hoisted:** `{before.hoist}` → `{after.hoist}`")
        if before.mentionable != after.mentionable:
            changes.append(f"**Mentionable:** `{before.mentionable}` → `{after.mentionable}`")
        if not changes:
            return
        embed = cyber_embed(
            "Role Updated",
            f"**Role:** {after.mention} (`{after.id}`)\n" + "\n".join(changes),
            color=CYBER_VOID_ACCENT,
        )
        embed.timestamp = _utc_now()
        await self.service.dispatch_log(after.guild, "role", embed)

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel) -> None:
        embed = cyber_embed(
            "Channel Created",
            f"**Channel:** {channel.mention} (`{channel.name}` / `{channel.id}`)",
            color=CYBER_VOID_SUCCESS,
        )
        embed.timestamp = _utc_now()
        await self.service.dispatch_log(channel.guild, "channel", embed, dedup_key=f"ch_create:{channel.id}")

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        embed = cyber_embed(
            "Channel Deleted",
            f"**Channel:** `{channel.name}` (`{channel.id}`)",
            color=CYBER_VOID_ERROR,
        )
        embed.timestamp = _utc_now()
        await self.service.dispatch_log(channel.guild, "channel", embed, dedup_key=f"ch_delete:{channel.id}")

    @commands.Cog.listener()
    async def on_guild_channel_update(
        self,
        before: discord.abc.GuildChannel,
        after: discord.abc.GuildChannel,
    ) -> None:
        changes: list[str] = []
        if before.name != after.name:
            changes.append(f"**Name:** `{before.name}` → `{after.name}`")
        if before.category_id != after.category_id:
            changes.append(f"**Category ID:** `{before.category_id}` → `{after.category_id}`")
        if getattr(before, "topic", None) != getattr(after, "topic", None):
            changes.append("**Topic:** updated")
        if getattr(before, "slowmode_delay", None) != getattr(after, "slowmode_delay", None):
            changes.append(
                f"**Slowmode:** `{getattr(before, 'slowmode_delay', 0)}s` → `{getattr(after, 'slowmode_delay', 0)}s`"
            )
        if not changes:
            return
        embed = cyber_embed(
            "Channel Updated",
            f"**Channel:** {after.mention} (`{after.id}`)\n" + "\n".join(changes),
            color=CYBER_VOID_ACCENT,
        )
        embed.timestamp = _utc_now()
        await self.service.dispatch_log(after.guild, "channel", embed)

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        if member.bot:
            return
        if before.channel is None and after.channel is not None:
            title = "Voice Joined"
            desc = f"**Member:** {_format_user(member)}\n**Channel:** {after.channel.mention}"
            color = CYBER_VOID_SUCCESS
        elif before.channel is not None and after.channel is None:
            title = "Voice Left"
            desc = f"**Member:** {_format_user(member)}\n**Channel:** {before.channel.mention}"
            color = CYBER_VOID_WARNING
        elif before.channel is not None and after.channel is not None and before.channel.id != after.channel.id:
            title = "Voice Moved"
            desc = (
                f"**Member:** {_format_user(member)}\n"
                f"**From:** {before.channel.mention}\n"
                f"**To:** {after.channel.mention}"
            )
            color = CYBER_VOID_ACCENT
        else:
            state_changes: list[str] = []
            if before.mute != after.mute:
                state_changes.append(f"**Server Mute:** `{before.mute}` → `{after.mute}`")
            if before.deaf != after.deaf:
                state_changes.append(f"**Server Deafen:** `{before.deaf}` → `{after.deaf}`")
            if not state_changes:
                return
            title = "Voice State Updated"
            desc = f"**Member:** {_format_user(member)}\n" + "\n".join(state_changes)
            color = CYBER_VOID_ACCENT

        embed = cyber_embed(title, desc, color=color)
        embed.timestamp = _utc_now()
        await self.service.dispatch_log(member.guild, "voice", embed)

    # ------------------------------------------------------------------
    # Commands (/logging & !logging)
    # ------------------------------------------------------------------

    @commands.hybrid_group(
        name="logging",
        description="Configure server event logging and channels.",
        fallback="status",
    )
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    @scoped_cooldown(rate=3, per=5.0, scope="user")
    async def logging_group(self, ctx: commands.Context) -> None:
        await self._send_status(ctx)

    async def _send_status(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        cfg = await self.service.get_config(ctx.guild.id)
        master_state = "Enabled" if cfg.enabled else "Disabled"
        default_ch = _channel_label(ctx.guild, cfg.default_channel_id)
        lines: list[str] = []
        for cat in LOG_CATEGORIES:
            state_icon = "ON" if cfg.is_category_enabled(cat) else "OFF"
            ch_txt = _channel_label(ctx.guild, cfg.get_explicit_channel_id(cat), cfg.default_channel_id)
            lines.append(f"- `{cat}` ({CATEGORY_LABELS[cat]}): **{state_icon}** → {ch_txt}")

        embed = cyber_embed(
            f"Logging Status — {ctx.guild.name}",
            f"**Master State:** `{master_state}`\n**Default Channel:** {default_ch}",
            color=CYBER_VOID_PRIMARY if cfg.enabled else CYBER_VOID_ACCENT,
        )
        add_safe_field(embed, "Categories", "\n".join(lines), inline=False)
        await ctx.send(embed=embed, ephemeral=True)

    @logging_group.command(name="enable", description="Enable server event logging.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def logging_enable(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        await self.service.set_enabled(ctx.guild.id, True)
        await ctx.send(
            embed=success_embed("Logging Enabled", "Server event logging is now enabled."),
            ephemeral=True,
        )

    @logging_group.command(name="disable", description="Disable server event logging.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def logging_disable(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        await self.service.set_enabled(ctx.guild.id, False)
        await ctx.send(
            embed=success_embed("Logging Disabled", "Server event logging is now disabled."),
            ephemeral=True,
        )

    @logging_group.command(name="channel", description="Set the destination channel for default or a logging category.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def logging_channel(
        self,
        ctx: commands.Context,
        category: str,
        channel: discord.TextChannel,
    ) -> None:
        assert ctx.guild is not None
        try:
            norm = normalize_category(category, allow_default=True)
        except ValueError as exc:
            await ctx.send(embed=error_embed("Invalid Category", str(exc)), ephemeral=True)
            return

        if channel.guild.id != ctx.guild.id:
            await ctx.send(
                embed=error_embed("Invalid Channel", "Destination channel must belong to this server."),
                ephemeral=True,
            )
            return

        await self.service.set_channel(ctx.guild.id, norm, channel.id)

        warning = ""
        bot_member = ctx.guild.me
        if bot_member is not None and callable(getattr(channel, "permissions_for", None)):
            perms = channel.permissions_for(bot_member)
            missing = []
            if not perms.send_messages:
                missing.append("Send Messages")
            if not perms.embed_links:
                missing.append("Embed Links")
            if missing:
                warning = f"\n\n**Warning:** I am missing `{', '.join(missing)}` in {channel.mention}."

        label = "Default" if norm == "default" else CATEGORY_LABELS[norm]
        await ctx.send(
            embed=success_embed(
                "Logging Channel Updated",
                f"Set **{label}** (`{norm}`) logs to {channel.mention}.{warning}",
            ),
            ephemeral=True,
        )

    @logging_group.command(name="toggle", description="Enable or disable a specific logging event category.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def logging_toggle(self, ctx: commands.Context, category: str) -> None:
        assert ctx.guild is not None
        try:
            norm = normalize_category(category, allow_default=False)
        except ValueError as exc:
            await ctx.send(embed=error_embed("Invalid Category", str(exc)), ephemeral=True)
            return

        new_state, _ = await self.service.toggle_category(ctx.guild.id, norm)
        state_txt = "enabled" if new_state else "disabled"
        await ctx.send(
            embed=success_embed(
                "Logging Category Updated",
                f"**{CATEGORY_LABELS[norm]}** (`{norm}`) is now **{state_txt}**.",
            ),
            ephemeral=True,
        )

    @logging_group.command(name="reset", description="Reset all server logging configuration after confirmation.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def logging_reset(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        view = ConfirmActionView(author_id=ctx.author.id)
        msg = await ctx.send(
            embed=cyber_embed(
                "Confirm Logging Reset",
                "Reset all logging settings and configured channels for this server?",
                color=CYBER_VOID_WARNING,
            ),
            view=view,
            ephemeral=True,
        )
        await view.wait()
        if view.confirmed is not True:
            await _safe_edit_message(
                msg,
                embed=error_embed("Cancelled", "Logging configuration reset was cancelled."),
            )
            return
        await self.service.reset_config(ctx.guild.id)
        await _safe_edit_message(
            msg,
            embed=success_embed("Logging Reset", "All logging settings for this server have been reset."),
        )
