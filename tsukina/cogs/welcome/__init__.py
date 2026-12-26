"""Welcome cog package."""

from __future__ import annotations

from discord.ext import commands

from tsukina.cogs.welcome.cog import Welcome


async def setup(bot: commands.Bot) -> None:
    """Register the Welcome cog with the bot."""
    await bot.add_cog(Welcome(bot))
