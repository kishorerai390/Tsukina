"""Suggestions cog package."""

from __future__ import annotations

from discord.ext import commands

from tsukina.cogs.suggestions.cog import Suggestions
from tsukina.ui.suggestion_views import SuggestionVoteItem


async def setup(bot: commands.Bot) -> None:
    """Register the Suggestions cog and persistent vote items."""
    bot.add_dynamic_items(SuggestionVoteItem)
    await bot.add_cog(Suggestions(bot))
