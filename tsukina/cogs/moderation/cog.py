"""Moderation cog providing 16 hybrid moderation and case-management commands."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

import discord
from discord.ext import commands

from tsukina.core.checks import guild_only, require_level
from tsukina.core.cooldowns import scoped_cooldown
from tsukina.core.permissions import AccessLevel
from tsukina.services.moderation_service import (
    ModerationPermissionError,
    ModerationService,
    normalize_reason,
    validate_bot_permissions,
    validate_moderator_permissions,
    validate_role_hierarchy,
    validate_target_hierarchy,
)
from tsukina.services.punishment_service import (
    PUNISHMENT_TYPES,
    VIOLATION_TYPES,
    PunishmentService,
)
from tsukina.ui.embeds import (
    CYBER_VOID_ACCENT,
    CYBER_VOID_PRIMARY,
    CYBER_VOID_WARNING,
    cyber_embed,
    error_embed,
    success_embed,
)
from tsukina.ui.punishment_wizard import PunishmentEntryView
from tsukina.ui.views import ConfirmActionView
from tsukina.utils.time import (
    MAX_SLOWMODE_SECONDS,
    MAX_TIMEOUT_SECONDS,
    format_duration,
    parse_duration,
)

logger = logging.getLogger(__name__)


class Moderation(commands.Cog):
    """Server moderation, warnings, channel controls, and case management."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.service = ModerationService(bot.db)  # type: ignore[attr-defined]
        self.punishments = PunishmentService(bot.db, self.service)  # type: ignore[attr-defined]

    async def _record_case_safe(
        self,
        ctx: commands.Context,
        *,
        target_id: int,
        action: str,
        reason: str,
        duration_seconds: int | None = None,
    ) -> int | None:
        assert ctx.guild is not None
        try:
            case_id = await self.service.create_case(
                guild_id=ctx.guild.id,
                target_id=target_id,
                moderator_id=ctx.author.id,
                action=action,
                reason=reason,
                duration_seconds=duration_seconds,
            )
        except Exception:
            logger.exception(
                "Failed to record moderation case (guild=%s action=%s target=%s)",
                ctx.guild.id,
                action,
                target_id,
            )
            return None

        logging_cog = self.bot.get_cog("Logging")
        if logging_cog is not None and callable(getattr(logging_cog, "log_moderation_action", None)):
            try:
                await logging_cog.log_moderation_action(
                    ctx.guild,
                    case_id=case_id,
                    action=action,
                    moderator_id=ctx.author.id,
                    target_id=target_id,
                    reason=reason,
                    duration_seconds=duration_seconds,
                )
            except Exception:
                logger.warning(
                    "Failed to dispatch moderation log (guild=%s case=%s action=%s)",
                    ctx.guild.id,
                    case_id,
                    action,
                )
        return case_id

    async def _confirm(self, ctx: commands.Context, prompt: str) -> bool:
        view = ConfirmActionView(author_id=ctx.author.id)
        msg = await ctx.send(
            embed=cyber_embed("Confirm Action", prompt, color=CYBER_VOID_WARNING),
            view=view,
        )
        await view.wait()
        if view.confirmed is not True:
            await msg.edit(
                embed=error_embed("Cancelled", "Moderation action was cancelled or timed out."),
                view=None,
            )
            return False
        await msg.edit(view=None)
        return True

    # ------------------------------------------------------------------
    # Punishments
    # ------------------------------------------------------------------

    @commands.hybrid_command(name="ban", description="Ban a member from the server.")
    @guild_only()
    @scoped_cooldown(rate=2, per=5.0, scope="user")
    async def ban(
        self,
        ctx: commands.Context,
        member: discord.Member,
        *,
        reason: str | None = None,
    ) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        bot_member = ctx.guild.me
        validate_moderator_permissions(ctx.author, "ban_members")
        validate_bot_permissions(bot_member, "ban_members")
        validate_target_hierarchy(ctx.guild, ctx.author, bot_member, member)

        clean_reason = normalize_reason(reason)
        if not await self._confirm(
            ctx, f"Are you sure you want to **ban** {member.mention}?\n**Reason:** {clean_reason}"
        ):
            return

        try:
            await member.ban(reason=f"[{ctx.author}] {clean_reason}")
        except discord.HTTPException as exc:
            await ctx.send(embed=error_embed("Ban Failed", f"Discord API error: {exc}"))
            return

        case_id = await self._record_case_safe(
            ctx, target_id=member.id, action="ban", reason=clean_reason
        )
        case_text = f"Case #{case_id}" if case_id is not None else "Case logging failed"
        await ctx.send(
            embed=success_embed(
                "Member Banned",
                f"**User:** {member.mention} (`{member.id}`)\n**Reason:** {clean_reason}\n**Record:** {case_text}",
            )
        )

    @commands.hybrid_command(name="unban", description="Unban a user by their Discord user ID.")
    @guild_only()
    @scoped_cooldown(rate=2, per=5.0, scope="user")
    async def unban(
        self,
        ctx: commands.Context,
        user_id: str,
        *,
        reason: str | None = None,
    ) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        validate_moderator_permissions(ctx.author, "ban_members")
        validate_bot_permissions(ctx.guild.me, "ban_members")

        try:
            uid = int(user_id.strip())
        except ValueError:
            await ctx.send(embed=error_embed("Invalid User ID", "Provide a valid numeric Discord user ID."))
            return

        clean_reason = normalize_reason(reason)
        user = discord.Object(id=uid)
        try:
            await ctx.guild.unban(user, reason=f"[{ctx.author}] {clean_reason}")
        except discord.NotFound:
            await ctx.send(embed=error_embed("Not Found", f"User `{uid}` is not currently banned."))
            return
        except discord.HTTPException as exc:
            await ctx.send(embed=error_embed("Unban Failed", f"Discord API error: {exc}"))
            return

        case_id = await self._record_case_safe(
            ctx, target_id=uid, action="unban", reason=clean_reason
        )
        case_text = f"Case #{case_id}" if case_id is not None else "Case logging failed"
        await ctx.send(
            embed=success_embed(
                "User Unbanned",
                f"**User ID:** `{uid}`\n**Reason:** {clean_reason}\n**Record:** {case_text}",
            )
        )

    @commands.hybrid_command(name="kick", description="Kick a member from the server.")
    @guild_only()
    @scoped_cooldown(rate=2, per=5.0, scope="user")
    async def kick(
        self,
        ctx: commands.Context,
        member: discord.Member,
        *,
        reason: str | None = None,
    ) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        bot_member = ctx.guild.me
        validate_moderator_permissions(ctx.author, "kick_members")
        validate_bot_permissions(bot_member, "kick_members")
        validate_target_hierarchy(ctx.guild, ctx.author, bot_member, member)

        clean_reason = normalize_reason(reason)
        try:
            await member.kick(reason=f"[{ctx.author}] {clean_reason}")
        except discord.HTTPException as exc:
            await ctx.send(embed=error_embed("Kick Failed", f"Discord API error: {exc}"))
            return

        case_id = await self._record_case_safe(
            ctx, target_id=member.id, action="kick", reason=clean_reason
        )
        case_text = f"Case #{case_id}" if case_id is not None else "Case logging failed"
        await ctx.send(
            embed=success_embed(
                "Member Kicked",
                f"**User:** {member.mention} (`{member.id}`)\n**Reason:** {clean_reason}\n**Record:** {case_text}",
            )
        )

    @commands.hybrid_command(name="timeout", description="Timeout a member for a duration (e.g. 10m, 2h, 7d).")
    @guild_only()
    @scoped_cooldown(rate=2, per=5.0, scope="user")
    async def timeout(
        self,
        ctx: commands.Context,
        member: discord.Member,
        duration: str,
        *,
        reason: str | None = None,
    ) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        bot_member = ctx.guild.me
        validate_moderator_permissions(ctx.author, "moderate_members")
        validate_bot_permissions(bot_member, "moderate_members")
        validate_target_hierarchy(ctx.guild, ctx.author, bot_member, member)

        try:
            delta = parse_duration(duration, max_seconds=MAX_TIMEOUT_SECONDS)
        except ValueError as exc:
            await ctx.send(embed=error_embed("Invalid Duration", str(exc)))
            return

        clean_reason = normalize_reason(reason)
        seconds = int(delta.total_seconds())
        try:
            await member.timeout(delta, reason=f"[{ctx.author}] {clean_reason}")
        except discord.HTTPException as exc:
            await ctx.send(embed=error_embed("Timeout Failed", f"Discord API error: {exc}"))
            return

        case_id = await self._record_case_safe(
            ctx,
            target_id=member.id,
            action="timeout",
            reason=clean_reason,
            duration_seconds=seconds,
        )
        case_text = f"Case #{case_id}" if case_id is not None else "Case logging failed"
        await ctx.send(
            embed=success_embed(
                "Member Timed Out",
                f"**User:** {member.mention} (`{member.id}`)\n"
                f"**Duration:** `{format_duration(seconds)}`\n"
                f"**Reason:** {clean_reason}\n**Record:** {case_text}",
            )
        )

    @commands.hybrid_command(name="untimeout", description="Remove an active timeout from a member.")
    @guild_only()
    @scoped_cooldown(rate=2, per=5.0, scope="user")
    async def untimeout(
        self,
        ctx: commands.Context,
        member: discord.Member,
        *,
        reason: str | None = None,
    ) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        bot_member = ctx.guild.me
        validate_moderator_permissions(ctx.author, "moderate_members")
        validate_bot_permissions(bot_member, "moderate_members")
        validate_target_hierarchy(ctx.guild, ctx.author, bot_member, member)

        clean_reason = normalize_reason(reason)
        try:
            await member.timeout(None, reason=f"[{ctx.author}] {clean_reason}")
        except discord.HTTPException as exc:
            await ctx.send(embed=error_embed("Untimeout Failed", f"Discord API error: {exc}"))
            return

        case_id = await self._record_case_safe(
            ctx, target_id=member.id, action="untimeout", reason=clean_reason
        )
        case_text = f"Case #{case_id}" if case_id is not None else "Case logging failed"
        await ctx.send(
            embed=success_embed(
                "Timeout Removed",
                f"**User:** {member.mention} (`{member.id}`)\n**Reason:** {clean_reason}\n**Record:** {case_text}",
            )
        )

    # ------------------------------------------------------------------
    # Warnings
    # ------------------------------------------------------------------

    @commands.hybrid_command(name="warn", description="Issue a warning to a member.")
    @guild_only()
    @scoped_cooldown(rate=3, per=5.0, scope="user")
    async def warn(
        self,
        ctx: commands.Context,
        member: discord.Member,
        *,
        reason: str | None = None,
    ) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        validate_moderator_permissions(ctx.author, "moderate_members")
        validate_target_hierarchy(ctx.guild, ctx.author, ctx.guild.me, member)

        clean_reason = normalize_reason(reason)
        try:
            case_id = await self.service.create_warning(
                guild_id=ctx.guild.id,
                target_id=member.id,
                moderator_id=ctx.author.id,
                reason=clean_reason,
            )
        except Exception:
            logger.exception("Failed to create warning for user %s in guild %s", member.id, ctx.guild.id)
            await ctx.send(embed=error_embed("Database Error", "Failed to save warning to the database."))
            return

        await ctx.send(
            embed=success_embed(
                "Member Warned",
                f"**User:** {member.mention} (`{member.id}`)\n**Reason:** {clean_reason}\n**Record:** Case #{case_id}",
            )
        )

    @commands.hybrid_command(name="warnings", description="View active warnings for a member.")
    @guild_only()
    @scoped_cooldown(rate=3, per=5.0, scope="user")
    async def warnings(self, ctx: commands.Context, member: discord.Member) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        validate_moderator_permissions(ctx.author, "moderate_members")

        rows = await self.service.get_warnings(ctx.guild.id, member.id, active_only=True)
        if not rows:
            await ctx.send(
                embed=cyber_embed(
                    "Warnings",
                    f"{member.mention} has no active warnings.",
                    color=CYBER_VOID_ACCENT,
                )
            )
            return

        embed = cyber_embed(
            f"Active Warnings — {member}",
            f"Total active warnings: **{len(rows)}**",
            color=CYBER_VOID_PRIMARY,
        )
        for row in rows[:10]:
            embed.add_field(
                name=f"Case #{row['case_id']} • {row['created_at']}",
                value=f"**Reason:** {row['reason']}\n**Moderator:** <@{row['moderator_id']}>",
                inline=False,
            )
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="clearwarnings", description="Revoke all active warnings for a member.")
    @guild_only()
    @scoped_cooldown(rate=2, per=5.0, scope="user")
    async def clearwarnings(self, ctx: commands.Context, member: discord.Member) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        validate_moderator_permissions(ctx.author, "moderate_members")

        if not await self._confirm(
            ctx, f"Revoke all active warnings for {member.mention}? Historical records will be preserved."
        ):
            return

        try:
            revoked = await self.service.clear_warnings(ctx.guild.id, member.id, ctx.author.id)
        except Exception:
            logger.exception("Failed to clear warnings for %s in guild %s", member.id, ctx.guild.id)
            await ctx.send(embed=error_embed("Database Error", "Failed to revoke warnings."))
            return

        await ctx.send(
            embed=success_embed(
                "Warnings Revoked",
                f"Revoked **{revoked}** active warning(s) for {member.mention}.",
            )
        )

    # ------------------------------------------------------------------
    # Channel Moderation
    # ------------------------------------------------------------------

    _PURGEABLE_CHANNEL_TYPES = (
        discord.TextChannel,
        discord.VoiceChannel,
        discord.StageChannel,
        discord.Thread,
    )

    @staticmethod
    def _supports_purge(channel: object) -> bool:
        """Return True if the channel supports guild message history purging."""
        return isinstance(channel, Moderation._PURGEABLE_CHANNEL_TYPES) and callable(
            getattr(channel, "purge", None)
        )

    @staticmethod
    def _effective_channel_permissions(
        channel: object,
        member: discord.Member,
    ) -> discord.Permissions:
        """Return effective permissions for `member` in `channel`, falling back to guild permissions."""
        perms_for = getattr(channel, "permissions_for", None)
        if callable(perms_for):
            resolved = perms_for(member)
            if isinstance(resolved, discord.Permissions):
                return resolved
        return member.guild_permissions

    @commands.hybrid_command(name="purge", description="Bulk delete 1 to 100 recent messages in this channel.")
    @guild_only()
    @scoped_cooldown(rate=2, per=5.0, scope="guild")
    async def purge(self, ctx: commands.Context, amount: int) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        is_server_owner = ctx.guild.owner_id == ctx.author.id
        supports_purge = self._supports_purge(ctx.channel)

        if supports_purge:
            author_perms = self._effective_channel_permissions(ctx.channel, ctx.author)
            if not is_server_owner and not author_perms.manage_messages:
                raise ModerationPermissionError(
                    "You lack the required Discord permission(s) in this channel: `Manage Messages`."
                )

            bot_perms = self._effective_channel_permissions(ctx.channel, ctx.guild.me)
            missing_bot_perms: list[str] = []
            if not bot_perms.manage_messages:
                missing_bot_perms.append("Manage Messages")
            if not bot_perms.read_message_history:
                missing_bot_perms.append("Read Message History")
            if missing_bot_perms:
                formatted = ", ".join(missing_bot_perms)
                raise ModerationPermissionError(
                    f"I lack the required Discord permission(s) in this channel: `{formatted}`."
                )
        else:
            if not is_server_owner:
                validate_moderator_permissions(ctx.author, "manage_messages")
            validate_bot_permissions(ctx.guild.me, "manage_messages")

        if amount < 1 or amount > 100:
            await ctx.send(embed=error_embed("Invalid Amount", "Amount must be between `1` and `100`."))
            return

        if not supports_purge:
            await ctx.send(
                embed=error_embed(
                    "Unsupported Channel",
                    "Purge only works in text channels, threads, and voice/stage channel text chats.",
                )
            )
            return

        interaction = getattr(ctx, "interaction", None)
        if interaction is not None and not interaction.response.is_done():
            await ctx.defer()

        try:
            if interaction is None and ctx.message is not None:
                invoke_id = ctx.message.id
                deleted = await ctx.channel.purge(
                    limit=amount + 1,
                    check=lambda m: m.id != invoke_id,
                )
                try:
                    await ctx.message.delete()
                except discord.HTTPException:
                    pass
            else:
                deleted = await ctx.channel.purge(limit=amount)
        except discord.Forbidden:
            await ctx.send(
                embed=error_embed(
                    "Missing Permissions",
                    "I don't have permission to read history or delete messages in this channel.",
                )
            )
            return
        except discord.HTTPException as exc:
            if exc.code == 50034:
                await ctx.send(
                    embed=error_embed(
                        "Messages Too Old",
                        "Discord only allows bulk deleting messages under 14 days old.",
                    )
                )
            else:
                await ctx.send(embed=error_embed("Purge Failed", f"Discord API error: {exc}"))
            return

        channel_name = getattr(ctx.channel, "name", str(ctx.channel.id))
        channel_mention = getattr(ctx.channel, "mention", f"<#{ctx.channel.id}>")
        case_id = await self._record_case_safe(
            ctx,
            target_id=ctx.channel.id,
            action="purge",
            reason=f"Purged {len(deleted)} message(s) in #{channel_name}",
        )
        case_text = f"Case #{case_id}" if case_id is not None else "Case logging failed"
        await ctx.send(
            embed=success_embed(
                "Messages Purged",
                f"Deleted **{len(deleted)}** message(s) in {channel_mention}.\n**Record:** {case_text}",
            ),
            delete_after=5.0,
        )

    @commands.hybrid_command(name="slowmode", description="Set channel slowmode (e.g. 10s, 5m, or 0s to disable).")
    @guild_only()
    @scoped_cooldown(rate=2, per=5.0, scope="guild")
    async def slowmode(self, ctx: commands.Context, duration: str) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        validate_moderator_permissions(ctx.author, "manage_channels")
        validate_bot_permissions(ctx.guild.me, "manage_channels")

        if not isinstance(ctx.channel, discord.TextChannel):
            await ctx.send(embed=error_embed("Unsupported Channel", "Slowmode only works in text channels."))
            return

        if duration.strip().lower() in {"0", "0s", "off", "disable"}:
            seconds = 0
        else:
            try:
                delta = parse_duration(duration, max_seconds=MAX_SLOWMODE_SECONDS)
                seconds = int(delta.total_seconds())
            except ValueError as exc:
                await ctx.send(embed=error_embed("Invalid Duration", str(exc)))
                return

        try:
            await ctx.channel.edit(slowmode_delay=seconds, reason=f"Slowmode updated by {ctx.author}")
        except discord.HTTPException as exc:
            await ctx.send(embed=error_embed("Slowmode Failed", f"Discord API error: {exc}"))
            return

        case_id = await self._record_case_safe(
            ctx,
            target_id=ctx.channel.id,
            action="slowmode",
            reason=f"Set slowmode to {format_duration(seconds)} in #{ctx.channel.name}",
            duration_seconds=seconds,
        )
        case_text = f"Case #{case_id}" if case_id is not None else "Case logging failed"
        await ctx.send(
            embed=success_embed(
                "Slowmode Updated",
                f"Slowmode in {ctx.channel.mention} set to `{format_duration(seconds)}`.\n**Record:** {case_text}",
            )
        )

    @commands.hybrid_command(name="lock", description="Lock the current text channel for @everyone.")
    @guild_only()
    @scoped_cooldown(rate=2, per=5.0, scope="guild")
    async def lock(self, ctx: commands.Context, *, reason: str | None = None) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        validate_moderator_permissions(ctx.author, "manage_channels")
        validate_bot_permissions(ctx.guild.me, "manage_channels")

        if not isinstance(ctx.channel, discord.TextChannel):
            await ctx.send(embed=error_embed("Unsupported Channel", "Lock only works in text channels."))
            return

        clean_reason = normalize_reason(reason)
        overwrite = ctx.channel.overwrites_for(ctx.guild.default_role)
        overwrite.send_messages = False
        try:
            await ctx.channel.set_permissions(
                ctx.guild.default_role,
                overwrite=overwrite,
                reason=f"[{ctx.author}] {clean_reason}",
            )
        except discord.HTTPException as exc:
            await ctx.send(embed=error_embed("Lock Failed", f"Discord API error: {exc}"))
            return

        case_id = await self._record_case_safe(
            ctx, target_id=ctx.channel.id, action="lock", reason=clean_reason
        )
        case_text = f"Case #{case_id}" if case_id is not None else "Case logging failed"
        await ctx.send(
            embed=success_embed(
                "Channel Locked",
                f"{ctx.channel.mention} has been locked.\n**Reason:** {clean_reason}\n**Record:** {case_text}",
            )
        )

    @commands.hybrid_command(name="unlock", description="Unlock the current text channel for @everyone.")
    @guild_only()
    @scoped_cooldown(rate=2, per=5.0, scope="guild")
    async def unlock(self, ctx: commands.Context, *, reason: str | None = None) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        validate_moderator_permissions(ctx.author, "manage_channels")
        validate_bot_permissions(ctx.guild.me, "manage_channels")

        if not isinstance(ctx.channel, discord.TextChannel):
            await ctx.send(embed=error_embed("Unsupported Channel", "Unlock only works in text channels."))
            return

        clean_reason = normalize_reason(reason)
        overwrite = ctx.channel.overwrites_for(ctx.guild.default_role)
        overwrite.send_messages = None
        try:
            await ctx.channel.set_permissions(
                ctx.guild.default_role,
                overwrite=overwrite,
                reason=f"[{ctx.author}] {clean_reason}",
            )
        except discord.HTTPException as exc:
            await ctx.send(embed=error_embed("Unlock Failed", f"Discord API error: {exc}"))
            return

        case_id = await self._record_case_safe(
            ctx, target_id=ctx.channel.id, action="unlock", reason=clean_reason
        )
        case_text = f"Case #{case_id}" if case_id is not None else "Case logging failed"
        await ctx.send(
            embed=success_embed(
                "Channel Unlocked",
                f"{ctx.channel.mention} has been unlocked.\n**Reason:** {clean_reason}\n**Record:** {case_text}",
            )
        )

    # ------------------------------------------------------------------
    # Management
    # ------------------------------------------------------------------

    @commands.hybrid_command(name="nick", description="Change or reset a member's nickname.")
    @guild_only()
    @scoped_cooldown(rate=2, per=5.0, scope="user")
    async def nick(
        self,
        ctx: commands.Context,
        member: discord.Member,
        *,
        nickname: str | None = None,
    ) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        bot_member = ctx.guild.me
        validate_moderator_permissions(ctx.author, "manage_nicknames")
        validate_bot_permissions(bot_member, "manage_nicknames")
        validate_target_hierarchy(ctx.guild, ctx.author, bot_member, member)

        new_nick = nickname.strip()[:32] if nickname and nickname.strip() else None
        try:
            await member.edit(nick=new_nick, reason=f"Nickname updated by {ctx.author}")
        except discord.HTTPException as exc:
            await ctx.send(embed=error_embed("Nickname Failed", f"Discord API error: {exc}"))
            return

        case_id = await self._record_case_safe(
            ctx,
            target_id=member.id,
            action="nick",
            reason=f"Set nickname to '{new_nick or 'reset'}'",
        )
        case_text = f"Case #{case_id}" if case_id is not None else "Case logging failed"
        await ctx.send(
            embed=success_embed(
                "Nickname Updated",
                f"**User:** {member.mention}\n**Nickname:** `{new_nick or 'Reset'}`\n**Record:** {case_text}",
            )
        )

    @commands.hybrid_command(name="role", description="Add or remove a role from a member.")
    @guild_only()
    @scoped_cooldown(rate=2, per=5.0, scope="user")
    async def role(
        self,
        ctx: commands.Context,
        member: discord.Member,
        role: discord.Role,
    ) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        bot_member = ctx.guild.me
        validate_moderator_permissions(ctx.author, "manage_roles")
        validate_bot_permissions(bot_member, "manage_roles")
        validate_role_hierarchy(ctx.guild, ctx.author, bot_member, role)

        removing = role in member.roles
        try:
            if removing:
                await member.remove_roles(role, reason=f"Role removed by {ctx.author}")
            else:
                await member.add_roles(role, reason=f"Role added by {ctx.author}")
        except discord.HTTPException as exc:
            await ctx.send(embed=error_embed("Role Update Failed", f"Discord API error: {exc}"))
            return

        action_label = "Removed" if removing else "Added"
        case_id = await self._record_case_safe(
            ctx,
            target_id=member.id,
            action="role",
            reason=f"{action_label} role {role.name} ({role.id})",
        )
        case_text = f"Case #{case_id}" if case_id is not None else "Case logging failed"
        await ctx.send(
            embed=success_embed(
                f"Role {action_label}",
                f"**User:** {member.mention}\n**Role:** {role.mention}\n**Record:** {case_text}",
            )
        )

    _DANGEROUS_ROLE_PERMS: tuple[str, ...] = (
        "administrator",
        "manage_guild",
        "manage_roles",
        "manage_channels",
        "ban_members",
        "kick_members",
    )

    @classmethod
    def _dangerous_role_permissions(cls, role: discord.Role) -> list[str]:
        perms = getattr(role, "permissions", None)
        if perms is None:
            return []
        return [
            p.replace("_", " ").title()
            for p in cls._DANGEROUS_ROLE_PERMS
            if bool(getattr(perms, p, False)) is True
        ]

    @staticmethod
    def _extract_retry_after(exc: discord.HTTPException) -> float:
        retry = getattr(exc, "retry_after", None)
        if isinstance(retry, (int, float)) and retry > 0:
            return min(float(retry), 30.0)
        resp = getattr(exc, "response", None)
        headers = getattr(resp, "headers", None)
        if headers is not None:
            raw = headers.get("Retry-After")
            if raw is not None:
                try:
                    val = float(raw)
                    if val > 0:
                        return min(val, 30.0)
                except (TypeError, ValueError):
                    pass
        return 1.0

    async def _log_roleall_audit(
        self,
        guild_id: int,
        actor_id: int,
        action: str,
        details: str,
    ) -> None:
        db = getattr(self.bot, "db", None)
        if db is None or getattr(db, "connection", None) is None:
            return
        try:
            await db.log_audit(guild_id, actor_id, action, details)
        except Exception as exc:
            logger.warning("Failed to log roleall audit entry in guild %s: %s", guild_id, exc)

    @staticmethod
    async def _deliver_roleall_summary(ctx: commands.Context, embed: discord.Embed) -> None:
        try:
            await ctx.send(embed=embed)
        except (discord.NotFound, discord.HTTPException) as exc:
            logger.warning("Primary roleall summary send failed (%s); falling back to channel.send.", exc)
            channel = getattr(ctx, "channel", None)
            if channel is not None and callable(getattr(channel, "send", None)):
                try:
                    await channel.send(embed=embed)
                except discord.HTTPException as ch_exc:
                    logger.warning("Channel fallback for roleall summary also failed: %s", ch_exc)

    @commands.hybrid_command(
        name="roleall",
        aliases=["rolehumans"],
        description="Add a role to all human members in the server.",
    )
    @guild_only()
    @scoped_cooldown(rate=1, per=30.0, scope="guild")
    async def roleall(
        self,
        ctx: commands.Context,
        role: discord.Role,
    ) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        bot_member = ctx.guild.me
        validate_moderator_permissions(ctx.author, "manage_roles")
        validate_bot_permissions(bot_member, "manage_roles")

        if role.is_default():
            await ctx.send(
                embed=error_embed("Invalid Role", "Cannot assign the `@everyone` role."),
                ephemeral=True,
            )
            return
        if role.managed:
            await ctx.send(
                embed=error_embed(
                    "Invalid Role",
                    f"{role.mention} is managed by an integration or bot and cannot be assigned manually.",
                ),
                ephemeral=True,
            )
            return

        validate_role_hierarchy(ctx.guild, ctx.author, bot_member, role)

        # Phase 2: Require explicit confirmation for privileged roles
        dangerous_perms = self._dangerous_role_permissions(role)
        if dangerous_perms:
            confirm_view = ConfirmActionView(ctx.author.id, timeout=30.0)
            perm_list = ", ".join(f"`{p}`" for p in dangerous_perms)
            await ctx.send(
                embed=cyber_embed(
                    "Privileged Role Confirmation",
                    f"{role.mention} grants elevated permission(s): {perm_list}.\n\n"
                    "Confirm that you want to assign this role to **every human member** in the server.",
                    color=CYBER_VOID_WARNING,
                ),
                view=confirm_view,
                ephemeral=True,
            )
            await confirm_view.wait()
            if confirm_view.confirmed is not True:
                await self._log_roleall_audit(
                    ctx.guild.id,
                    ctx.author.id,
                    "moderation.roleall.cancelled",
                    f"role={role.id} reason=privileged_confirmation_declined",
                )
                await self._deliver_roleall_summary(
                    ctx,
                    error_embed("Cancelled", "Bulk role assignment was cancelled before starting."),
                )
                return

        interaction = getattr(ctx, "interaction", None)
        if interaction is None or not interaction.response.is_done():
            await ctx.defer()

        # Phase 5: Member intent and chunking check
        cache_warning: str | None = None
        intents = getattr(self.bot, "intents", None)
        if intents is not None and getattr(intents, "members", True) is False:
            cache_warning = "Server Members Intent is disabled; member list may be incomplete."
        elif getattr(ctx.guild, "chunked", True) is False and callable(getattr(ctx.guild, "chunk", None)):
            try:
                await ctx.guild.chunk(cache=True)
            except Exception as exc:
                logger.warning("Failed to chunk guild %s for roleall: %s", ctx.guild.id, exc)
                cache_warning = "Member cache could not be fully loaded; some offline members may be skipped."

        bots_ignored = 0
        already_had = 0
        targets: list[discord.Member] = []
        for member in ctx.guild.members:
            if member.bot:
                bots_ignored += 1
                continue
            if role in member.roles:
                already_had += 1
                continue
            targets.append(member)

        added = 0
        failed = 0
        departed = 0
        remaining = len(targets)
        status = "completed"
        abort_reason: str | None = None
        delay = 0.25

        try:
            for member in targets:
                try:
                    await member.add_roles(
                        role,
                        reason=f"Bulk roleall by {ctx.author} ({ctx.author.id})",
                    )
                    added += 1
                    delay = max(0.25, delay * 0.9)
                except discord.HTTPException as exc:
                    err_code = getattr(exc, "code", None)
                    err_status = getattr(exc, "status", None)

                    if err_code == 10011 or (err_status == 404 and err_code != 10007):
                        status = "aborted_role_deleted"
                        abort_reason = "The target role was deleted during execution."
                        logger.warning("Aborting roleall in guild %s: role %s deleted.", ctx.guild.id, role.id)
                        break

                    if err_code == 50013 or (err_status == 403 and err_code != 10007):
                        status = "aborted_missing_permissions"
                        abort_reason = "Bot lost Manage Roles permission or role hierarchy changed during execution."
                        logger.warning("Aborting roleall in guild %s: missing permissions for role %s.", ctx.guild.id, role.id)
                        break

                    if err_code == 10007:
                        departed += 1
                        remaining -= 1
                        logger.info("Skipping departed member %s during roleall in guild %s.", member.id, ctx.guild.id)
                        continue

                    if err_status == 429:
                        wait_for = self._extract_retry_after(exc)
                        delay = min(2.0, max(delay * 1.5, wait_for))
                        logger.warning("Rate limited during roleall in guild %s; waiting %.2fs.", ctx.guild.id, wait_for)
                        await asyncio.sleep(wait_for)
                        try:
                            await member.add_roles(
                                role,
                                reason=f"Bulk roleall by {ctx.author} ({ctx.author.id})",
                            )
                            added += 1
                        except discord.HTTPException as retry_exc:
                            retry_code = getattr(retry_exc, "code", None)
                            retry_status = getattr(retry_exc, "status", None)
                            if retry_code == 10011 or (retry_status == 404 and retry_code != 10007):
                                status = "aborted_role_deleted"
                                abort_reason = "The target role was deleted during execution."
                                logger.warning("Aborting roleall in guild %s during retry: role %s deleted.", ctx.guild.id, role.id)
                                break
                            if retry_code == 50013 or (retry_status == 403 and retry_code != 10007):
                                status = "aborted_missing_permissions"
                                abort_reason = "Bot lost Manage Roles permission or role hierarchy changed during execution."
                                logger.warning("Aborting roleall in guild %s during retry: missing permissions for role %s.", ctx.guild.id, role.id)
                                break
                            if retry_code == 10007:
                                departed += 1
                                remaining -= 1
                                logger.info("Skipping departed member %s during roleall retry in guild %s.", member.id, ctx.guild.id)
                                continue
                            failed += 1
                            logger.warning("roleall retry failed for member %s in guild %s: %s", member.id, ctx.guild.id, retry_exc)
                    else:
                        failed += 1
                        logger.warning(
                            "roleall failed for member %s in guild %s (role %s): %s",
                            member.id,
                            ctx.guild.id,
                            role.id,
                            exc,
                        )

                remaining -= 1
                await asyncio.sleep(delay)
        except asyncio.CancelledError:
            status = "cancelled"
            abort_reason = "Operation was cancelled before completion."
            raise
        finally:
            audit_details = (
                f"status={status} role={role.id} added={added} "
                f"already_had={already_had} departed={departed} failed={failed} "
                f"remaining={remaining} bots_ignored={bots_ignored}"
            )
            await self._log_roleall_audit(
                ctx.guild.id,
                ctx.author.id,
                "moderation.roleall",
                audit_details,
            )

        summary_lines = [
            f"**Status:** `{status}`",
            f"**Role:** {role.mention}",
            f"**Added:** `{added}`",
            f"**Already Had Role:** `{already_had}`",
            f"**Departed:** `{departed}`",
            f"**Failed:** `{failed}`",
            f"**Remaining:** `{remaining}`",
            f"**Bots Ignored:** `{bots_ignored}`",
        ]
        if abort_reason:
            summary_lines.append(f"\n**Stopped Early:** {abort_reason}")
        if cache_warning:
            summary_lines.append(f"\n**Warning:** {cache_warning}")

        summary_title = (
            "Bulk Role Assignment Complete"
            if status == "completed"
            else "Bulk Role Assignment Stopped Early"
        )
        embed = (
            success_embed(summary_title, "\n".join(summary_lines))
            if status == "completed"
            else cyber_embed(summary_title, "\n".join(summary_lines), color=CYBER_VOID_WARNING)
        )
        await self._deliver_roleall_summary(ctx, embed)

    # ------------------------------------------------------------------
    # Case Management
    # ------------------------------------------------------------------

    @commands.hybrid_command(name="modlogs", description="View recent moderation cases for the server or a member.")
    @guild_only()
    @scoped_cooldown(rate=3, per=5.0, scope="user")
    async def modlogs(
        self,
        ctx: commands.Context,
        member: discord.Member | None = None,
    ) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        validate_moderator_permissions(ctx.author, "moderate_members")

        rows = await self.service.get_modlogs(
            ctx.guild.id,
            target_id=member.id if member else None,
            limit=10,
        )
        if not rows:
            await ctx.send(
                embed=cyber_embed(
                    "Moderation Logs",
                    "No moderation cases found.",
                    color=CYBER_VOID_ACCENT,
                )
            )
            return

        title = f"Moderation Logs — {member}" if member else f"Moderation Logs — {ctx.guild.name}"
        embed = cyber_embed(title, f"Showing latest **{len(rows)}** case(s).", color=CYBER_VOID_PRIMARY)
        for row in rows:
            embed.add_field(
                name=f"Case #{row['case_id']} • {row['action'].upper()}",
                value=(
                    f"**Target:** <@{row['target_id']}> (`{row['target_id']}`)\n"
                    f"**Moderator:** <@{row['moderator_id']}>\n"
                    f"**Reason:** {row['reason']}"
                ),
                inline=False,
            )
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="case", description="View details for a specific moderation case ID.")
    @guild_only()
    @scoped_cooldown(rate=3, per=5.0, scope="user")
    async def case(self, ctx: commands.Context, case_id: int) -> None:
        assert ctx.guild is not None and isinstance(ctx.author, discord.Member)
        validate_moderator_permissions(ctx.author, "moderate_members")

        row = await self.service.get_case(ctx.guild.id, case_id)
        if row is None:
            await ctx.send(embed=error_embed("Case Not Found", f"No case found with ID `#{case_id}`."))
            return

        embed = cyber_embed(
            f"Case #{row['case_id']} — {row['action'].upper()}",
            f"**Reason:** {row['reason']}",
            color=CYBER_VOID_PRIMARY,
        )
        embed.add_field(name="Target", value=f"<@{row['target_id']}> (`{row['target_id']}`)", inline=True)
        embed.add_field(name="Moderator", value=f"<@{row['moderator_id']}> (`{row['moderator_id']}`)", inline=True)
        if row["duration_seconds"]:
            embed.add_field(name="Duration", value=format_duration(int(row["duration_seconds"])), inline=True)
        embed.set_footer(text=f"Created at {row['created_at']}")
        await ctx.send(embed=embed)

    # ------------------------------------------------------------------
    # Punishment Configuration
    # ------------------------------------------------------------------

    @commands.hybrid_group(
        name="punishment",
        description="Configure automated punishments for moderation violations.",
        fallback="list",
    )
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    @scoped_cooldown(rate=3, per=5.0, scope="user")
    async def punishment(self, ctx: commands.Context) -> None:
        """List all configured punishments for this server."""
        await self._send_punishment_list(ctx)

    async def _send_punishment_list(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        configs = await self.punishments.list_configs(ctx.guild.id)
        if not configs:
            await ctx.send(
                embed=cyber_embed(
                    "Punishment Configuration",
                    f"No automated punishments configured.\n"
                    f"**Valid violations:** `{', '.join(VIOLATION_TYPES)}`\n"
                    f"**Valid punishments:** `{', '.join(PUNISHMENT_TYPES)}`",
                    color=CYBER_VOID_ACCENT,
                )
            )
            return

        embed = cyber_embed(
            f"Punishment Configuration — {ctx.guild.name}",
            "Configured automated enforcement rules:",
            color=CYBER_VOID_PRIMARY,
        )
        for cfg in configs:
            dur = f" (`{format_duration(cfg.duration_seconds)}`)" if cfg.duration_seconds else ""
            embed.add_field(
                name=cfg.violation_type,
                value=f"**Punishment:** `{cfg.punishment_type}`{dur}",
                inline=True,
            )
        await ctx.send(embed=embed)

    @punishment.command(name="set", description="Set the punishment for a specific violation.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def punishment_set(
        self,
        ctx: commands.Context,
        violation: str | None = None,
        action: str | None = None,
        duration: str | None = None,
    ) -> None:
        assert ctx.guild is not None
        if violation is None and action is None:
            view = PunishmentEntryView(
                author_id=ctx.author.id,
                guild_id=ctx.guild.id,
                service=self.punishments,
            )
            await ctx.send(
                embed=cyber_embed(
                    "Configure Automatic Punishment",
                    "Choose what Tsukina should do when a violation is detected.",
                    color=CYBER_VOID_PRIMARY,
                ),
                view=view,
                ephemeral=True,
            )
            return

        if violation is None or action is None:
            await ctx.send(
                embed=error_embed(
                    "Missing Arguments",
                    "Provide both `violation` and `action`, or run `/punishment set` with no arguments to open the interactive wizard.",
                ),
                ephemeral=True,
            )
            return

        duration_seconds: int | None = None
        if duration is not None:
            try:
                delta = parse_duration(duration, max_seconds=MAX_TIMEOUT_SECONDS)
                duration_seconds = int(delta.total_seconds())
            except ValueError as exc:
                await ctx.send(embed=error_embed("Invalid Duration", str(exc)))
                return

        try:
            cfg = await self.punishments.set_config(
                guild_id=ctx.guild.id,
                violation_type=violation,
                punishment_type=action,
                updated_by=ctx.author.id,
                duration_seconds=duration_seconds,
            )
        except ValueError as exc:
            await ctx.send(embed=error_embed("Invalid Configuration", str(exc)))
            return

        dur_text = f"\n**Duration:** `{format_duration(cfg.duration_seconds)}`" if cfg.duration_seconds else ""
        await ctx.send(
            embed=success_embed(
                "Punishment Configured",
                f"**Violation:** `{cfg.violation_type}`\n**Punishment:** `{cfg.punishment_type}`{dur_text}",
            )
        )

    @punishment.command(name="view", description="View the configured punishment for a violation or 'all'.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def punishment_view(self, ctx: commands.Context, violation: str = "all") -> None:
        assert ctx.guild is not None
        if violation.strip().lower() == "all":
            configs = {
                c.violation_type: c
                for c in await self.punishments.list_configs(ctx.guild.id)
            }
            embed = cyber_embed(
                f"Punishment Configuration — {ctx.guild.name}",
                "All registered violations:",
                color=CYBER_VOID_PRIMARY,
            )
            for vdef in self.punishments.registry.all():
                cfg = configs.get(vdef.id)
                if cfg is None:
                    embed.add_field(
                        name=f"{vdef.display_name} (`{vdef.id}`)",
                        value="Not configured",
                        inline=True,
                    )
                else:
                    dur = format_duration(cfg.duration_seconds) if cfg.duration_seconds else "N/A"
                    embed.add_field(
                        name=f"{vdef.display_name} (`{vdef.id}`)",
                        value=(
                            f"**Action:** `{cfg.punishment_type}`\n"
                            f"**Duration:** `{dur}`\n"
                            f"**Trigger count:** `{cfg.trigger_count}`"
                        ),
                        inline=True,
                    )
            await ctx.send(embed=embed)
            return

        try:
            cfg = await self.punishments.get_config(ctx.guild.id, violation)
        except ValueError as exc:
            await ctx.send(embed=error_embed("Invalid Violation", str(exc)))
            return

        if cfg is None:
            await ctx.send(
                embed=error_embed(
                    "Not Configured",
                    f"No punishment is configured for `{violation.strip().lower()}`.",
                )
            )
            return

        dur_text = f"\n**Duration:** `{format_duration(cfg.duration_seconds)}`" if cfg.duration_seconds else ""
        await ctx.send(
            embed=cyber_embed(
                f"Punishment — {cfg.violation_type}",
                f"**Punishment:** `{cfg.punishment_type}`{dur_text}\n**Trigger count:** `{cfg.trigger_count}`",
                color=CYBER_VOID_PRIMARY,
            )
        )

    @punishment.command(name="reset", description="Remove the configured punishment for a violation.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def punishment_reset(self, ctx: commands.Context, violation: str) -> None:
        assert ctx.guild is not None
        removed = await self.punishments.reset_config(
            ctx.guild.id, violation, actor_id=ctx.author.id
        )
        if not removed:
            await ctx.send(
                embed=error_embed(
                    "Not Found",
                    f"No punishment was configured for `{violation.strip().lower()}`.",
                )
            )
            return

        await ctx.send(
            embed=success_embed(
                "Punishment Reset",
                f"Removed automated punishment for `{violation.strip().lower()}`.",
            )
        )
