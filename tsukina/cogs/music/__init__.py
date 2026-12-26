"""Music cog package."""

from __future__ import annotations

from discord.ext import commands

from tsukina.cogs.music.cog import Music


async def setup(bot: commands.Bot) -> None:
    """Register the Music cog."""
    await bot.add_cog(Music(bot))
