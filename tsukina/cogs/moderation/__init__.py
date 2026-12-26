"""Moderation cog package."""

from __future__ import annotations

from discord.ext import commands

from tsukina.cogs.moderation.cog import Moderation


async def setup(bot: commands.Bot) -> None:
    """Register the Moderation cog with the bot."""
    await bot.add_cog(Moderation(bot))
