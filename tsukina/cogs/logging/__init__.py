"""Server event logging cog package."""

from __future__ import annotations

from discord.ext import commands

from tsukina.cogs.logging.cog import Logging


async def setup(bot: commands.Bot) -> None:
    """Register the Logging cog with the bot."""
    await bot.add_cog(Logging(bot))
