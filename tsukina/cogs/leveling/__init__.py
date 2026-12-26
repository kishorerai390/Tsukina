"""Leveling cog package."""

from __future__ import annotations

from discord.ext import commands

from tsukina.cogs.leveling.cog import Leveling


async def setup(bot: commands.Bot) -> None:
    """Register the Leveling cog with the bot."""
    await bot.add_cog(Leveling(bot))
