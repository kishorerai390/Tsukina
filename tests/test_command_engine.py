"""Tests for Phase 2 Advanced Command Engine."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from tsukina.core.command_registry import CommandRegistry
from tsukina.core.cooldowns import CooldownManager
from tsukina.core.errors import (
    CommandCooldownError,
    GuildOnlyError,
    InsufficientAccessError,
    handle_command_error,
)
from tsukina.core.permissions import AccessLevel, get_user_access_level, has_access_level
from tsukina.database import Database


@pytest.mark.asyncio
async def test_access_levels_hierarchy() -> None:
    bot = MagicMock(spec=commands.Bot)
    bot.is_owner = AsyncMock(return_value=False)

    guild = MagicMock(spec=discord.Guild)
    guild.owner_id = 999

    member = MagicMock(spec=discord.Member)
    member.id = 100
    member.guild_permissions = discord.Permissions.none()
    assert await get_user_access_level(bot, member, guild) == AccessLevel.MEMBER

    member.guild_permissions = discord.Permissions(manage_messages=True)
    assert await get_user_access_level(bot, member, guild) == AccessLevel.MODERATOR

    member.guild_permissions = discord.Permissions(administrator=True)
    assert await get_user_access_level(bot, member, guild) == AccessLevel.ADMINISTRATOR

    member.id = 999
    assert await get_user_access_level(bot, member, guild) == AccessLevel.SERVER_OWNER
    assert await has_access_level(bot, member, AccessLevel.MODERATOR, guild) is True

    bot.is_owner = AsyncMock(return_value=True)
    assert await get_user_access_level(bot, member, guild) == AccessLevel.BOT_OWNER


def test_cooldown_manager_user_and_guild_scopes() -> None:
    mgr = CooldownManager()
    assert mgr.check_and_trigger("ping", "user", 1, rate=1, per=10.0) == 0.0
    with pytest.raises(CommandCooldownError):
        mgr.check_and_trigger("ping", "user", 1, rate=1, per=10.0)

    # Different user is not rate-limited
    assert mgr.check_and_trigger("ping", "user", 2, rate=1, per=10.0) == 0.0

    # Guild scope is independent
    assert mgr.check_and_trigger("ping", "guild", 500, rate=1, per=10.0) == 0.0
    with pytest.raises(CommandCooldownError):
        mgr.check_and_trigger("ping", "guild", 500, rate=1, per=10.0)

    mgr.reset("ping")
    assert mgr.check_and_trigger("ping", "user", 1, rate=1, per=10.0) == 0.0


@pytest.mark.asyncio
async def test_command_registry_from_bot_with_general_cog() -> None:
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    await bot.load_extension("tsukina.cogs.general")

    registry = CommandRegistry.from_bot(bot, prefix="!")
    names = [c.name for c in registry.all()]
    assert names == ["about", "help", "ping"]
    assert all(c.hybrid for c in registry.all())

    await bot.close()


@pytest.mark.asyncio
async def test_handle_command_error_sends_embed() -> None:
    ctx = MagicMock(spec=commands.Context)
    ctx.send = AsyncMock()
    ctx.command = MagicMock()
    ctx.command.qualified_name = "ping"

    await handle_command_error(ctx, InsufficientAccessError(AccessLevel.ADMINISTRATOR, AccessLevel.MEMBER))
    await handle_command_error(ctx, CommandCooldownError(2.5, "user"))
    await handle_command_error(ctx, GuildOnlyError())

    assert ctx.send.await_count == 3


@pytest.mark.asyncio
async def test_database_audit_logging(tmp_path: Path) -> None:
    db = Database(tmp_path / "audit.db")
    await db.connect()
    await db.initialize()

    row_id = await db.log_audit(guild_id=123, actor_id=456, action="COMMAND_SYNC", details="2 commands")
    assert row_id > 0

    row = await db.fetchone("SELECT guild_id, actor_id, action, details FROM audit_logs WHERE id = ?", (row_id,))
    assert row is not None
    assert row["guild_id"] == 123
    assert row["actor_id"] == 456
    assert row["action"] == "COMMAND_SYNC"
    assert row["details"] == "2 commands"

    await db.close()
