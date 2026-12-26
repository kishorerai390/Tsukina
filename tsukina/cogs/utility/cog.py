"""Utility cog: personal reminders, serverinfo, and userinfo."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import discord
from discord.ext import commands, tasks

from tsukina.core.cooldowns import scoped_cooldown
from tsukina.services.leveling_service import LevelingService
from tsukina.services.prefix_service import PrefixService
from tsukina.services.reminder_service import ReminderService, parse_duration
from tsukina.ui.embeds import (
    CYBER_VOID_ACCENT,
    CYBER_VOID_PRIMARY,
    add_safe_field,
    cyber_embed,
    error_embed,
    success_embed,
)

logger = logging.getLogger(__name__)


def build_serverinfo_embed(guild: discord.Guild) -> discord.Embed:
    """Build a Cyber Void server information embed."""
    text_channels = len(getattr(guild, "text_channels", []))
    voice_channels = len(getattr(guild, "voice_channels", []))
    role_count = max(0, len(getattr(guild, "roles", [])) - 1)
    owner_text = f"<@{guild.owner_id}>" if getattr(guild, "owner_id", None) else "Unknown"
    created_ts = int(guild.created_at.timestamp()) if getattr(guild, "created_at", None) else None
    created_text = f"<t:{created_ts}:D> (<t:{created_ts}:R>)" if created_ts else "Unknown"

    embed = cyber_embed(
        f"Server Info — {guild.name}",
        f"**ID:** `{guild.id}`\n**Owner:** {owner_text}\n**Created:** {created_text}",
        color=CYBER_VOID_PRIMARY,
        footer="TSUKINA • UTILITY",
    )
    add_safe_field(embed, "Members", str(guild.member_count or "Unknown"), inline=True)
    add_safe_field(embed, "Channels", f"💬 {text_channels}  •  🔊 {voice_channels}", inline=True)
    add_safe_field(embed, "Roles", str(role_count), inline=True)
    add_safe_field(
        embed,
        "Boosts",
        f"Level {guild.premium_tier} ({guild.premium_subscription_count or 0} boosts)",
        inline=True,
    )
    add_safe_field(embed, "Verification", str(guild.verification_level).title(), inline=True)
    if getattr(guild, "icon", None):
        embed.set_thumbnail(url=guild.icon.url)
    return embed


def build_userinfo_embed(
    member: discord.Member,
    *,
    level: int | None = None,
    xp: int | None = None,
) -> discord.Embed:
    """Build a Cyber Void member information embed."""
    created_ts = int(member.created_at.timestamp()) if getattr(member, "created_at", None) else None
    joined_ts = int(member.joined_at.timestamp()) if getattr(member, "joined_at", None) else None
    roles = [r.mention for r in reversed(getattr(member, "roles", [])) if not r.is_default()]
    roles_text = ", ".join(roles[:10]) if roles else "None"
    if len(roles) > 10:
        roles_text += f" (+{len(roles) - 10} more)"

    kind = "Bot" if member.bot else "Human"
    nick = member.nick or "None"
    embed = cyber_embed(
        f"User Info — {member.display_name}",
        f"**Username:** `{member.name}`\n**ID:** `{member.id}`\n**Type:** `{kind}`\n**Nickname:** `{nick}`",
        color=CYBER_VOID_ACCENT,
        footer="TSUKINA • UTILITY",
    )
    add_safe_field(
        embed,
        "Account Created",
        f"<t:{created_ts}:D> (<t:{created_ts}:R>)" if created_ts else "Unknown",
        inline=True,
    )
    add_safe_field(
        embed,
        "Joined Server",
        f"<t:{joined_ts}:D> (<t:{joined_ts}:R>)" if joined_ts else "Unknown",
        inline=True,
    )
    if level is not None and xp is not None:
        add_safe_field(embed, "Leveling", f"Level `{level}` (`{xp} XP`)", inline=True)
    add_safe_field(embed, f"Roles ({len(roles)})", roles_text, inline=False)
    if getattr(member, "display_avatar", None):
        embed.set_thumbnail(url=member.display_avatar.url)
    return embed


class Utility(commands.Cog):
    """Personal reminders, serverinfo, and userinfo commands."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.service = ReminderService(bot.db)  # type: ignore[attr-defined]
        self.prefix_service: PrefixService = getattr(bot, "prefix_service", PrefixService(bot.db))  # type: ignore[attr-defined]

    async def cog_load(self) -> None:
        if not self.reminder_loop.is_running():
            self.reminder_loop.start()

    async def cog_unload(self) -> None:
        if self.reminder_loop.is_running():
            self.reminder_loop.cancel()

    async def run_reminder_cycle(self) -> None:
        if getattr(self.bot.db, "connection", None) is None:  # type: ignore[attr-defined]
            return
        due = await self.service.claim_due_reminders(limit=20)
        for rem in due:
            try:
                user = self.bot.get_user(rem.user_id)
                if user is None:
                    user = await self.bot.fetch_user(rem.user_id)
                embed = cyber_embed(
                    f"Reminder #{rem.id}",
                    rem.message,
                    color=CYBER_VOID_ACCENT,
                    footer=f"TSUKINA • REMINDERS • Server {rem.guild_id}",
                )
                await user.send(embed=embed)
                await self.service.mark_delivered(rem.id)
            except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
                await self.service.mark_retry_or_failed(rem.id, str(exc))
            except Exception as exc:
                logger.exception("Unexpected error delivering reminder #%s", rem.id)
                await self.service.mark_retry_or_failed(rem.id, str(exc))

    @tasks.loop(seconds=15.0)
    async def reminder_loop(self) -> None:
        try:
            await self.run_reminder_cycle()
        except Exception:
            logger.exception("Reminder scheduler cycle failed")

    @reminder_loop.before_loop
    async def before_reminder_loop(self) -> None:
        await self.bot.wait_until_ready()

    @commands.hybrid_command(name="remindme", description="Set a personal DM reminder (e.g. 10m, 2h, 1d).")
    @commands.guild_only()
    @scoped_cooldown(rate=2, per=10.0, scope="user")
    async def remindme(self, ctx: commands.Context, duration: str, *, message: str) -> None:
        assert ctx.guild is not None
        try:
            seconds = parse_duration(duration)
            rem = await self.service.create_reminder(
                ctx.guild.id,
                ctx.author.id,
                seconds,
                message,
                channel_id=ctx.channel.id,
            )
        except ValueError as exc:
            await ctx.send(embed=error_embed("Invalid Reminder", str(exc)), ephemeral=True)
            return

        due_ts = int(rem.due_at)
        await ctx.send(
            embed=success_embed(
                f"Reminder #{rem.id} Scheduled",
                f"I'll DM you <t:{due_ts}:R> (<t:{due_ts}:f>).",
            ),
            ephemeral=True,
        )

    @commands.hybrid_command(name="reminders", description="List your active personal reminders.")
    @commands.guild_only()
    async def reminders(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        rows = await self.service.list_user_reminders(ctx.author.id)
        if not rows:
            await ctx.send(
                embed=cyber_embed("Your Reminders", "You have no active reminders.", color=CYBER_VOID_PRIMARY),
                ephemeral=True,
            )
            return
        lines = [f"`#{r.id}` <t:{int(r.due_at)}:R> — {r.message[:80]}" for r in rows[:15]]
        await ctx.send(
            embed=cyber_embed("Your Reminders", "\n".join(lines), color=CYBER_VOID_PRIMARY),
            ephemeral=True,
        )

    @commands.hybrid_group(name="reminder", description="Manage your personal reminders.")
    @commands.guild_only()
    async def reminder(self, ctx: commands.Context) -> None:
        await self.reminders(ctx)

    @reminder.command(name="cancel", description="Cancel one of your active reminders.")
    @commands.guild_only()
    async def reminder_cancel(self, ctx: commands.Context, reminder_id: int) -> None:
        cancelled = await self.service.cancel_reminder(ctx.author.id, reminder_id)
        if not cancelled:
            await ctx.send(
                embed=error_embed("Not Found", f"Active reminder `#{reminder_id}` was not found."),
                ephemeral=True,
            )
            return
        await ctx.send(
            embed=success_embed("Reminder Cancelled", f"Reminder `#{reminder_id}` has been cancelled."),
            ephemeral=True,
        )

    @commands.hybrid_command(name="serverinfo", description="View information about this server.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def serverinfo(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        await ctx.send(embed=build_serverinfo_embed(ctx.guild))

    @commands.hybrid_command(name="userinfo", description="View information about a server member.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def userinfo(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        assert ctx.guild is not None
        target = member or ctx.author
        if not isinstance(target, discord.Member):
            await ctx.send(embed=error_embed("Unavailable", "Member information is only available in a server."), ephemeral=True)
            return
        level: int | None = None
        xp: int | None = None
        try:
            lvl_svc = LevelingService(self.bot.db)  # type: ignore[attr-defined]
            cfg = await lvl_svc.get_config(ctx.guild.id)
            if cfg.enabled:
                rank = await lvl_svc.get_rank(ctx.guild.id, target.id)
                level, xp = rank.level, rank.xp
        except Exception:
            pass
        await ctx.send(embed=build_userinfo_embed(target, level=level, xp=xp))

    @commands.hybrid_group(name="prefix", description="View or configure this server's command prefix.", fallback="view")
    @commands.guild_only()
    async def prefix(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        current = await self.prefix_service.get_prefix(ctx.guild.id)
        embed = cyber_embed(
            f"Server Prefix — {ctx.guild.name}",
            f"**Current Prefix:** `{current}`\n**Default Prefix:** `{self.prefix_service.default_prefix}`",
            color=CYBER_VOID_PRIMARY,
            footer="TSUKINA • CONFIGURATION",
        )
        await ctx.send(embed=embed)

    @prefix.command(name="set", description="Set a custom command prefix for this server (1-5 chars).")
    @commands.guild_only()
    @commands.has_permissions(manage_guild=True)
    async def prefix_set(self, ctx: commands.Context, new_prefix: str) -> None:
        assert ctx.guild is not None
        try:
            old_p, new_p = await self.prefix_service.set_prefix(ctx.guild.id, new_prefix, ctx.author.id)
        except ValueError as exc:
            await ctx.send(
                embed=error_embed("Invalid Prefix", str(exc), footer="TSUKINA • CONFIGURATION"),
                ephemeral=True,
            )
            return
        embed = success_embed(
            "Prefix Updated",
            f"**Old Prefix:** `{old_p}`\n**New Prefix:** `{new_p}`",
            footer="TSUKINA • CONFIGURATION",
        )
        await ctx.send(embed=embed)

    @prefix.command(name="reset", description="Reset this server's command prefix to the default.")
    @commands.guild_only()
    @commands.has_permissions(manage_guild=True)
    async def prefix_reset(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        old_p = await self.prefix_service.reset_prefix(ctx.guild.id)
        default_p = self.prefix_service.default_prefix
        embed = success_embed(
            "Prefix Reset",
            f"**Old Prefix:** `{old_p}`\n**Current Prefix:** `{default_p}`",
            footer="TSUKINA • CONFIGURATION",
        )
        await ctx.send(embed=embed)
