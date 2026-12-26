"""Automod cog package."""

from __future__ import annotations

from discord.ext import commands

from tsukina.cogs.automod.cog import Automod


async def setup(bot: commands.Bot) -> None:
    """Register the Automod cog with the bot."""
    await bot.add_cog(Automod(bot))
