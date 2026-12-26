"""Tickets cog package."""

from __future__ import annotations

from discord.ext import commands

from tsukina.cogs.tickets.cog import Tickets


async def setup(bot: commands.Bot) -> None:
    """Register the Tickets cog with the bot."""
    await bot.add_cog(Tickets(bot))
