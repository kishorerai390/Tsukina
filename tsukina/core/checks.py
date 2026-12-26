"""Centralized command check decorators."""

from __future__ import annotations

from discord.ext import commands

from tsukina.core.errors import GuildOnlyError, InsufficientAccessError
from tsukina.core.permissions import AccessLevel, get_user_access_level


def require_level(required: AccessLevel):
    """Command check requiring at least `required` AccessLevel."""

    async def predicate(ctx: commands.Context) -> bool:
        current = await get_user_access_level(ctx.bot, ctx.author, ctx.guild)
        if current < required:
            raise InsufficientAccessError(required=required, current=current)
        return True

    return commands.check(predicate)


def guild_only():
    """Command check requiring the command to be invoked inside a guild."""

    async def predicate(ctx: commands.Context) -> bool:
        if ctx.guild is None:
            raise GuildOnlyError()
        return True

    return commands.check(predicate)
