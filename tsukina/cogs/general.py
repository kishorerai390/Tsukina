"""General utility commands for Tsukina."""

from __future__ import annotations

import platform
import time

import discord
from discord.ext import commands

TSUKINA_PURPLE = discord.Color.from_rgb(138, 43, 226)
TSUKINA_CYAN = discord.Color.from_rgb(0, 212, 255)


class General(commands.Cog):
    """General information and health commands."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.hybrid_command(
        name="ping",
        description="Check Tsukina's WebSocket and response latency.",
    )
    async def ping(self, ctx: commands.Context) -> None:
        """Report WebSocket and round-trip message latency."""
        ws_latency_ms = round(self.bot.latency * 1000)
        start = time.perf_counter()

        embed = discord.Embed(
            title="Pong!",
            description="Checking Tsukina latency...",
            color=TSUKINA_CYAN,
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
    async def about(self, ctx: commands.Context) -> None:
        """Display bot status, version, and environment details."""
        ws_latency_ms = round(self.bot.latency * 1000)
        db = getattr(self.bot, "db", None)
        db_status = (
            "Connected"
            if db is not None and getattr(db, "connection", None) is not None
            else "Disconnected"
        )
        bot_name = getattr(getattr(self.bot, "config", None), "bot_name", "Tsukina")

        embed = discord.Embed(
            title=f"About {bot_name}",
            description="Modular Discord bot built with discord.py 2.x.",
            color=TSUKINA_PURPLE,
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


async def setup(bot: commands.Bot) -> None:
    """Register the General cog with the bot."""
    await bot.add_cog(General(bot))
