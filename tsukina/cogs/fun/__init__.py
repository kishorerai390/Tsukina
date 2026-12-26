"""Fun, personality, and rating cog package."""

from __future__ import annotations

from discord.ext import commands

from tsukina.cogs.fun.cog import Fun


async def setup(bot: commands.Bot) -> None:
    """Register the Fun cog."""
    await bot.add_cog(Fun(bot))
