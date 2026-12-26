"""Utility cog package."""

from __future__ import annotations

from discord.ext import commands

from tsukina.cogs.utility.cog import Utility


async def setup(bot: commands.Bot) -> None:
    """Register the Utility cog."""
    await bot.add_cog(Utility(bot))
