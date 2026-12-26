"""Games & interactive challenges cog package."""

from __future__ import annotations

from discord.ext import commands

from tsukina.cogs.games.cog import Games


async def setup(bot: commands.Bot) -> None:
    """Register the Games cog."""
    await bot.add_cog(Games(bot))
