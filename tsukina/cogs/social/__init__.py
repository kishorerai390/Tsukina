"""Social & Relationships cog package."""

from __future__ import annotations

from discord.ext import commands

from tsukina.cogs.social.cog import Social


async def setup(bot: commands.Bot) -> None:
    """Register the Social cog."""
    await bot.add_cog(Social(bot))
