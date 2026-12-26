"""General utility commands for Tsukina."""

from __future__ import annotations

import math
import platform
import time

import discord
from discord.ext import commands

from tsukina.core.command_registry import CommandRegistry
from tsukina.core.cooldowns import scoped_cooldown
from tsukina.ui.embeds import CYBER_VOID_ACCENT, CYBER_VOID_PRIMARY, cyber_embed
from tsukina.ui.views import PaginatedHelpView


class General(commands.Cog):
    """General information, help, and health commands."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.hybrid_command(
        name="ping",
        description="Check Tsukina's WebSocket and response latency.",
    )
    @scoped_cooldown(rate=1, per=3.0, scope="user")
    async def ping(self, ctx: commands.Context) -> None:
        """Report WebSocket and round-trip message latency."""
        ws_latency_ms = 0 if math.isnan(self.bot.latency) else round(self.bot.latency * 1000)
        start = time.perf_counter()

        embed = cyber_embed(
            title="Pong!",
            description="Checking Tsukina latency...",
            color=CYBER_VOID_ACCENT,
        )
        message = await ctx.send(embed=embed)

        round_trip_ms = round((time.perf_counter() - start) * 1000)
        embed.description = (
            f"**WebSocket Latency:** `{ws_latency_ms} ms`\n"
            f"**Response Latency:** `{round_trip_ms} ms`"
        )
        await message.edit(embed=embed)

    @commands.hybrid_command(
        name="about",
        description="Display information and status for Tsukina.",
    )
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def about(self, ctx: commands.Context) -> None:
        """Display bot status, version, and environment details."""
        ws_latency_ms = 0 if math.isnan(self.bot.latency) else round(self.bot.latency * 1000)
        db = getattr(self.bot, "db", None)
        db_status = (
            "Connected"
            if db is not None and getattr(db, "connection", None) is not None
            else "Disconnected"
        )
        bot_name = getattr(getattr(self.bot, "config", None), "bot_name", "Tsukina")

        embed = cyber_embed(
            title=f"About {bot_name}",
            description="Modular Discord bot built with discord.py 2.x.",
            color=CYBER_VOID_PRIMARY,
        )
        embed.add_field(name="Servers", value=str(len(self.bot.guilds)), inline=True)
        embed.add_field(name="Latency", value=f"{ws_latency_ms} ms", inline=True)
        embed.add_field(name="Database", value=db_status, inline=True)
        embed.add_field(
            name="Versions",
            value=(
                f"Python `{platform.python_version()}` • "
                f"discord.py `{discord.__version__}`"
            ),
            inline=False,
        )
        if self.bot.user and self.bot.user.display_avatar:
            embed.set_thumbnail(url=self.bot.user.display_avatar.url)

        await ctx.send(embed=embed)

    @commands.hybrid_command(
        name="help",
        description="Browse available Tsukina commands.",
    )
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def help_command(self, ctx: commands.Context) -> None:
        """Display a paginated list of available commands."""
        prefix = getattr(getattr(self.bot, "config", None), "default_prefix", "!")
        registry = CommandRegistry.from_bot(self.bot, prefix=prefix)
        grouped = registry.by_category()

        pages: list[discord.Embed] = []
        categories = list(grouped.items())
        total_pages = max(1, len(categories))

        for idx, (category, cmds) in enumerate(categories, start=1):
            embed = cyber_embed(
                title=f"Tsukina Help — {category}",
                description=f"Prefix: `{prefix}` or `/` slash commands.",
                color=CYBER_VOID_PRIMARY,
            )
            for meta in cmds:
                kind = "Hybrid" if meta.hybrid else "Prefix"
                embed.add_field(
                    name=f"{meta.usage} ({kind})",
                    value=meta.description,
                    inline=False,
                )
            embed.set_footer(text=f"Page {idx} of {total_pages}")
            pages.append(embed)

        if not pages:
            pages.append(
                cyber_embed(
                    title="Tsukina Help",
                    description="No commands are currently registered.",
                    color=CYBER_VOID_PRIMARY,
                )
            )

        if len(pages) == 1:
            await ctx.send(embed=pages[0])
            return

        view = PaginatedHelpView(pages=pages, author_id=ctx.author.id)
        await ctx.send(embed=pages[0], view=view)


async def setup(bot: commands.Bot) -> None:
    """Register the General cog with the bot."""
    await bot.add_cog(General(bot))
