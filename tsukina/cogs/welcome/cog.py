"""Welcome, goodbye, autorole, and member onboarding cog."""

from __future__ import annotations

import logging

import discord
from discord.ext import commands

from tsukina.core.checks import guild_only, require_level
from tsukina.core.cooldowns import scoped_cooldown
from tsukina.core.permissions import AccessLevel
from tsukina.services.welcome_service import WelcomeService, render_template
from tsukina.ui.embeds import CYBER_VOID_ACCENT, CYBER_VOID_PRIMARY, cyber_embed
from tsukina.ui.welcome_panel import OnboardingStartView, WelcomeControlPanelView

logger = logging.getLogger(__name__)


class Welcome(commands.Cog):
    """Welcome messages, goodbye messages, autoroles, and onboarding."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.service = WelcomeService(bot.db)  # type: ignore[attr-defined]

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        cfg = await self.service.get_config(member.guild.id)

        if cfg.welcome_enabled and cfg.welcome_channel_id:
            channel = member.guild.get_channel(cfg.welcome_channel_id)
            if isinstance(channel, discord.TextChannel):
                text = render_template(cfg.welcome_message, member, member.guild)
                view = (
                    OnboardingStartView(member.id, member.guild, self.service)
                    if cfg.onboarding_enabled
                    else None
                )
                try:
                    if cfg.welcome_use_embed:
                        embed = cyber_embed(
                            f"Welcome to {member.guild.name}!",
                            text,
                            color=CYBER_VOID_PRIMARY,
                        )
                        if member.display_avatar:
                            embed.set_thumbnail(url=member.display_avatar.url)
                        await channel.send(embed=embed, view=view)
                    else:
                        await channel.send(content=text, view=view)
                except discord.HTTPException as exc:
                    logger.warning("Failed to send welcome message in guild %s: %s", member.guild.id, exc)

        if cfg.welcome_dm_enabled and not member.bot:
            try:
                text = render_template(cfg.welcome_message, member, member.guild)
                await member.send(embed=cyber_embed(f"Welcome to {member.guild.name}!", text, color=CYBER_VOID_PRIMARY))
            except discord.HTTPException:
                pass

        if cfg.autorole_ids:
            await self.service.assign_autoroles(member, cfg)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        cfg = await self.service.get_config(member.guild.id)
        if not cfg.goodbye_enabled or not cfg.goodbye_channel_id:
            return
        channel = member.guild.get_channel(cfg.goodbye_channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        text = render_template(cfg.goodbye_message, member, member.guild)
        allowed = discord.AllowedMentions(users=True, roles=False, everyone=False)
        try:
            if cfg.goodbye_use_embed:
                await channel.send(
                    embed=cyber_embed("Member Left", text, color=CYBER_VOID_ACCENT),
                    allowed_mentions=allowed,
                )
            else:
                await channel.send(content=text, allowed_mentions=allowed)
        except discord.HTTPException as exc:
            logger.warning("Failed to send goodbye message in guild %s: %s", member.guild.id, exc)

    @commands.hybrid_group(
        name="welcome",
        description="Manage welcome, goodbye, autoroles, and onboarding.",
        fallback="panel",
    )
    @guild_only()
    @require_level(AccessLevel.ADMINISTRATOR)
    @scoped_cooldown(rate=3, per=5.0, scope="user")
    async def welcome(self, ctx: commands.Context) -> None:
        await self._send_panel(ctx)

    async def _send_panel(self, ctx: commands.Context) -> None:
        assert ctx.guild is not None
        view = WelcomeControlPanelView(
            author_id=ctx.author.id,
            guild=ctx.guild,
            service=self.service,
        )
        await ctx.send(embed=await view.build_embed(), view=view, ephemeral=True)
