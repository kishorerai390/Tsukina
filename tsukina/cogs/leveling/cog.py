"""Leveling cog: automatic XP listener, level-up announcements, and member commands."""

from __future__ import annotations

import logging

import discord
from discord.ext import commands

from tsukina.core.checks import guild_only, require_level
from tsukina.core.cooldowns import scoped_cooldown
from tsukina.core.permissions import AccessLevel
from tsukina.services.leveling_service import (
    LevelingService,
    total_xp_for_level,
    xp_for_level,
)
from tsukina.ui.embeds import (
    CYBER_VOID_ACCENT,
    CYBER_VOID_PRIMARY,
    CYBER_VOID_WARNING,
    cyber_embed,
    error_embed,
    success_embed,
)
from tsukina.ui.views import ConfirmActionView

logger = logging.getLogger(__name__)


class Leveling(commands.Cog):
    """XP progression, rank cards, and leaderboards."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.service = LevelingService(bot.db)  # type: ignore[attr-defined]

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if (
            message.guild is None
            or message.author.bot
            or message.webhook_id is not None
            or not message.content.strip()
        ):
            return

        ctx = await self.bot.get_context(message)
        if ctx.valid:
            return

        cfg = await self.service.get_config(message.guild.id)
        if not cfg.enabled or message.channel.id in cfg.ignored_channels:
            return

        try:
            res = await self.service.award_xp(
                message.guild.id,
                message.author.id,
                content=message.content,
                config=cfg,
            )
        except Exception:
            logger.exception("Failed to award XP (guild=%s user=%s)", message.guild.id, message.author.id)
            return

        if not res.awarded or not res.leveled_up:
            return

        if isinstance(message.author, discord.Member):
            await self.assign_level_rewards(message.author, res.old_level, res.new_level)

        target_chan = (
            message.guild.get_channel(cfg.announcement_channel_id)
            if cfg.announcement_channel_id
            else message.channel
        )
        if not isinstance(target_chan, discord.TextChannel):
            return

        try:
            text = cfg.announcement_template.format(
                mention=message.author.mention,
                username=message.author.name,
                user=str(message.author),
                level=res.new_level,
                server=message.guild.name,
            )
        except Exception:
            text = f"Congratulations {message.author.mention}! You reached **Level {res.new_level}**!"

        try:
            await target_chan.send(
                embed=cyber_embed("Level Up!", text, color=CYBER_VOID_ACCENT),
                allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
            )
        except discord.HTTPException as exc:
            logger.warning("Failed to send level-up announcement in guild %s: %s", message.guild.id, exc)

    @staticmethod
    def format_xp_progress(xp: int, level: int) -> tuple[str, int, int, int, int]:
        """Return (bar, current_in_level, next_req, percent, remaining) using leveling_service formulas."""
        next_req = xp_for_level(level)
        current_in_level = max(0, xp - total_xp_for_level(level))
        remaining = max(0, next_req - current_in_level)
        ratio = min(1.0, max(0.0, current_in_level / next_req)) if next_req > 0 else 1.0
        percent = int(ratio * 100)
        filled = min(10, max(0, int(ratio * 10)))
        bar = "🟪" * filled + "⬛" * (10 - filled)
        return bar, current_in_level, next_req, percent, remaining


    @commands.hybrid_command(name="rank", description="View your or another member's level and XP.")
    @guild_only()
    @scoped_cooldown(rate=1, per=3.0, scope="user")
    async def rank(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        assert ctx.guild is not None
        target = member or ctx.author
        info = await self.service.get_rank(ctx.guild.id, target.id)
        bar, current_in_level, next_req, percent, remaining = self.format_xp_progress(info.xp, info.level)

        embed = cyber_embed(
            f"Rank — {target.display_name}",
            f"**Server Rank:** `#{info.rank}`" if info.rank > 0 else "**Server Rank:** `Unranked`",
            color=CYBER_VOID_PRIMARY,
        )
        embed.add_field(name="Level", value=str(info.level), inline=True)
        embed.add_field(name="Total XP", value=str(info.xp), inline=True)
        embed.add_field(name="Progress", value=f"`{current_in_level} / {next_req} XP`", inline=True)
        embed.add_field(
            name="Level Progress",
            value=f"{bar} **{percent}%**\n`{remaining} XP` remaining to Level {info.level + 1}",
            inline=False,
        )
        if target.display_avatar:
            embed.set_thumbnail(url=target.display_avatar.url)
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="leaderboard", description="View the server's top XP members.")
    @guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def leaderboard(self, ctx: commands.Context, page: int = 1) -> None:
        assert ctx.guild is not None
        if page < 1:
            await ctx.send(embed=error_embed("Invalid Page", "Page number must be at least `1`."), ephemeral=True)
            return

        page_size = 10
        rows = await self.service.get_leaderboard(ctx.guild.id, limit=page * page_size)
        start = (page - 1) * page_size
        chunk = rows[start : start + page_size]

        if not chunk:
            await ctx.send(
                embed=cyber_embed(
                    f"Leaderboard — {ctx.guild.name}",
                    "No XP records found for this page.",
                    color=CYBER_VOID_ACCENT,
                )
            )
            return

        lines = [
            f"**#{entry.rank}** <@{entry.user_id}> — Level `{entry.level}` (`{entry.xp} XP`)"
            for entry in chunk
        ]
        await ctx.send(
            embed=cyber_embed(
                f"Leaderboard — {ctx.guild.name} (Page {page})",
                "\n".join(lines),
                color=CYBER_VOID_PRIMARY,
            )
        )

    @commands.hybrid_command(name="levels", description="View the XP progression formula and level thresholds.")
    @guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def levels(self, ctx: commands.Context) -> None:
        lines = [
            f"**Level {lvl}:** `{total_xp_for_level(lvl)} total XP` (+`{xp_for_level(lvl - 1)} XP` from Level {lvl - 1})"
            for lvl in (1, 2, 3, 5, 10, 20)
        ]
        await ctx.send(
            embed=cyber_embed(
                "Level Progression",
                "Each level requires `5 * level² + 50 * level + 100` XP from the previous level.\n\n"
                + "\n".join(lines),
                color=CYBER_VOID_PRIMARY,
            )
        )

    async def assign_level_rewards(
        self,
        member: discord.Member,
        old_level: int,
        new_level: int,
    ) -> list[int]:
        """Assign eligible role rewards for newly crossed levels."""
        if new_level <= old_level:
            return []
        guild = member.guild
        bot_member = guild.me
        if not bot_member.guild_permissions.manage_roles:
            return []

        rewards = await self.service.list_rewards(guild.id)
        to_add: list[discord.Role] = []
        for lvl, role_id in rewards:
            if old_level < lvl <= new_level:
                role = guild.get_role(role_id)
                if role is None or role.is_default() or role.managed or role >= bot_member.top_role:
                    continue
                if role not in member.roles and role not in to_add:
                    to_add.append(role)
        if not to_add:
            return []
        try:
            await member.add_roles(*to_add, reason=f"Level reward (Level {new_level})")
            return [r.id for r in to_add]
        except discord.HTTPException as exc:
            logger.warning("Failed to assign level rewards to %s in guild %s: %s", member.id, guild.id, exc)
            return []

    @commands.hybrid_group(
        name="leveling",
        description="Configure server leveling and XP rewards.",
        fallback="config",
    )
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    @scoped_cooldown(rate=3, per=5.0, scope="user")
    async def leveling(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        cfg = await self.service.get_config(ctx.guild.id)
        ch = f"<#{cfg.announcement_channel_id}>" if cfg.announcement_channel_id else "Current channel"
        await ctx.send(
            embed=cyber_embed(
                f"Leveling Config — {ctx.guild.name}",
                f"- **Enabled:** `{cfg.enabled}`\n"
                f"- **XP Range:** `{cfg.min_xp}–{cfg.max_xp}`\n"
                f"- **Cooldown:** `{cfg.cooldown_seconds}s`\n"
                f"- **Announcement Channel:** {ch}\n"
                f"- **Ignored Channels:** `{len(cfg.ignored_channels)}`",
                color=CYBER_VOID_PRIMARY,
            ),
            ephemeral=True,
        )

    @leveling.command(name="enable", description="Enable leveling in this server.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def leveling_enable(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        await self.service.update_config(ctx.guild.id, enabled=True)
        await ctx.send(embed=success_embed("Leveling Enabled", "XP & leveling is now enabled."), ephemeral=True)

    @leveling.command(name="disable", description="Disable leveling in this server.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def leveling_disable(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        await self.service.update_config(ctx.guild.id, enabled=False)
        await ctx.send(embed=success_embed("Leveling Disabled", "XP & leveling is now disabled."), ephemeral=True)

    @leveling.command(name="channel", description="Set or clear the level-up announcement channel.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def leveling_channel(self, ctx: commands.Context, channel: discord.TextChannel | None = None) -> None:
        assert ctx.guild is not None
        if channel is not None and channel.guild.id != ctx.guild.id:
            await ctx.send(embed=error_embed("Invalid Channel", "Channel must belong to this server."), ephemeral=True)
            return
        await self.service.update_config(ctx.guild.id, announcement_channel_id=channel.id if channel else None)
        msg = f"Announcements set to {channel.mention}." if channel else "Announcements set to current channel."
        await ctx.send(embed=success_embed("Channel Updated", msg), ephemeral=True)

    @leveling.command(name="ignore", description="Toggle a channel in the XP ignore list.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def leveling_ignore(self, ctx: commands.Context, channel: discord.TextChannel) -> None:
        assert ctx.guild is not None
        if channel.guild.id != ctx.guild.id:
            await ctx.send(embed=error_embed("Invalid Channel", "Channel must belong to this server."), ephemeral=True)
            return
        cfg = await self.service.get_config(ctx.guild.id)
        ignored = list(cfg.ignored_channels)
        if channel.id in ignored:
            ignored.remove(channel.id)
            action = "Removed"
        else:
            ignored.append(channel.id)
            action = "Added"
        await self.service.update_config(ctx.guild.id, ignored_channels=",".join(str(c) for c in ignored))
        await ctx.send(embed=success_embed("Ignored Channels Updated", f"{action} {channel.mention}."), ephemeral=True)

    @leveling.command(name="rewards", description="List, set, or remove level role rewards.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def leveling_rewards(
        self,
        ctx: commands.Context,
        level: int | None = None,
        role: discord.Role | None = None,
    ) -> None:
        assert ctx.guild is not None
        if level is None:
            rewards = await self.service.list_rewards(ctx.guild.id)
            desc = "\n".join(f"**Level {lvl}** → <@&{rid}>" for lvl, rid in rewards) or "No role rewards configured."
            await ctx.send(embed=cyber_embed("Level Rewards", desc, color=CYBER_VOID_PRIMARY), ephemeral=True)
            return
        if role is None:
            removed = await self.service.remove_reward(ctx.guild.id, level)
            if not removed:
                await ctx.send(embed=error_embed("Not Found", f"No reward configured for Level `{level}`."), ephemeral=True)
                return
            await ctx.send(embed=success_embed("Reward Removed", f"Removed reward for Level `{level}`."), ephemeral=True)
            return
        if role.guild.id != ctx.guild.id or role.is_default() or role.managed or role >= ctx.guild.me.top_role:
            await ctx.send(embed=error_embed("Invalid Role", "Role must belong to this server and be below my highest role."), ephemeral=True)
            return
        try:
            await self.service.set_reward(ctx.guild.id, level, role.id)
        except ValueError as exc:
            await ctx.send(embed=error_embed("Invalid Level", str(exc)), ephemeral=True)
            return
        await ctx.send(embed=success_embed("Reward Configured", f"Level `{level}` → {role.mention}."), ephemeral=True)

    @leveling.command(name="addxp", description="Add XP to a member.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def leveling_addxp(self, ctx: commands.Context, member: discord.Member, amount: int) -> None:
        assert ctx.guild is not None
        try:
            before = await self.service.get_rank(ctx.guild.id, member.id)
            after = await self.service.add_xp(ctx.guild.id, member.id, amount)
        except ValueError as exc:
            await ctx.send(embed=error_embed("Invalid Amount", str(exc)), ephemeral=True)
            return
        if after.level > before.level:
            await self.assign_level_rewards(member, before.level, after.level)
        await ctx.send(embed=success_embed("XP Added", f"{member.mention} now has `{after.xp} XP` (Level `{after.level}`)."), ephemeral=True)

    @leveling.command(name="removexp", description="Remove XP from a member.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def leveling_removexp(self, ctx: commands.Context, member: discord.Member, amount: int) -> None:
        assert ctx.guild is not None
        try:
            after = await self.service.remove_xp(ctx.guild.id, member.id, amount)
        except ValueError as exc:
            await ctx.send(embed=error_embed("Invalid Amount", str(exc)), ephemeral=True)
            return
        await ctx.send(embed=success_embed("XP Removed", f"{member.mention} now has `{after.xp} XP` (Level `{after.level}`)."), ephemeral=True)

    @leveling.command(name="reset", description="Reset XP for a member or the entire server.")
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    async def leveling_reset(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        assert ctx.guild is not None
        target_txt = member.mention if member else "the entire server"
        view = ConfirmActionView(author_id=ctx.author.id)
        msg = await ctx.send(
            embed=cyber_embed("Confirm XP Reset", f"Reset XP for {target_txt}?", color=CYBER_VOID_WARNING),
            view=view,
            ephemeral=True,
        )
        await view.wait()
        if view.confirmed is not True:
            await msg.edit(embed=error_embed("Cancelled", "XP reset was cancelled."), view=None)
            return
        await self.service.reset_xp(ctx.guild.id, member.id if member else None)
        await msg.edit(embed=success_embed("XP Reset", f"Reset XP for {target_txt}."), view=None)


async def setup(bot: commands.Bot) -> None:
    """Register the Leveling cog with the bot."""
    await bot.add_cog(Leveling(bot))
