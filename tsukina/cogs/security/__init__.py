"""Central security cog package."""

from __future__ import annotations

from discord.ext import commands

from tsukina.cogs.security.security import Security


async def setup(bot: commands.Bot) -> None:
    """Register the Security cog with the bot."""
    await bot.add_cog(Security(bot))
