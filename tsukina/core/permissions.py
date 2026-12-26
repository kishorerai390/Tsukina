"""Centralized access-level definitions and permission resolution."""

from __future__ import annotations

from enum import IntEnum

import discord
from discord.ext import commands


class AccessLevel(IntEnum):
    """Hierarchical access levels for Tsukina commands."""

    MEMBER = 1
    MODERATOR = 2
    ADMINISTRATOR = 3
    SERVER_OWNER = 4
    BOT_OWNER = 5


async def get_user_access_level(
    bot: commands.Bot,
    user: discord.abc.User,
    guild: discord.Guild | None = None,
) -> AccessLevel:
    """Resolve the highest AccessLevel held by a user in the given context."""
    if await bot.is_owner(user):
        return AccessLevel.BOT_OWNER

    if guild is not None and isinstance(user, discord.Member):
        if guild.owner_id == user.id:
            return AccessLevel.SERVER_OWNER
        perms = user.guild_permissions
        if perms.administrator:
            return AccessLevel.ADMINISTRATOR
        if perms.manage_guild or perms.kick_members or perms.ban_members or perms.manage_messages:
            return AccessLevel.MODERATOR

    return AccessLevel.MEMBER


async def has_access_level(
    bot: commands.Bot,
    user: discord.abc.User,
    required: AccessLevel,
    guild: discord.Guild | None = None,
) -> bool:
    """Return True if the user meets or exceeds the required AccessLevel."""
    current = await get_user_access_level(bot, user, guild)
    return current >= required
