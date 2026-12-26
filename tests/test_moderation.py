"""Comprehensive tests for Phase 3.2 Moderation System."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from tsukina.database import Database
from tsukina.services.moderation_service import (
    ModerationPermissionError,
    ModerationService,
    validate_bot_permissions,
    validate_moderator_permissions,
    validate_role_hierarchy,
    validate_target_hierarchy,
)
from tsukina.utils.time import (
    MAX_SLOWMODE_SECONDS,
    MAX_TIMEOUT_SECONDS,
    format_duration,
    parse_duration,
)


def _member(uid: int, *, role_pos: int = 1, perms: discord.Permissions | None = None) -> MagicMock:
    m = MagicMock(spec=discord.Member)
    m.id = uid
    m.guild_permissions = perms or discord.Permissions.none()
    m.top_role = MagicMock(spec=discord.Role)
    m.top_role.__le__ = lambda self, other: role_pos <= other.position
    m.top_role.__gt__ = lambda self, other: role_pos > other.position
    m.top_role.position = role_pos
    return m


def test_duration_parsing_and_bounds() -> None:
    assert parse_duration("10s").total_seconds() == 10
    assert parse_duration("10m").total_seconds() == 600
    assert parse_duration("2h").total_seconds() == 7200
    assert parse_duration("7d").total_seconds() == 604800
    assert format_duration(7265) == "2h 1m 5s"

    for bad in ("0s", "-5m", "abc", "10w", ""):
        with pytest.raises(ValueError):
            parse_duration(bad)

    with pytest.raises(ValueError):
        parse_duration("29d", max_seconds=MAX_TIMEOUT_SECONDS)

    with pytest.raises(ValueError):
        parse_duration("7h", max_seconds=MAX_SLOWMODE_SECONDS)


def test_permissions_and_hierarchy_protections() -> None:
    guild = MagicMock(spec=discord.Guild)
    guild.owner_id = 999

    bot_member = _member(1, role_pos=10, perms=discord.Permissions(ban_members=True))
    mod = _member(2, role_pos=5, perms=discord.Permissions(ban_members=True))
    low_mod = _member(3, role_pos=5, perms=discord.Permissions.none())
    target = _member(4, role_pos=3)
    high_target = _member(5, role_pos=8)
    owner = _member(999, role_pos=20)

    # Missing moderator permission
    with pytest.raises(ModerationPermissionError):
        validate_moderator_permissions(low_mod, "ban_members")

    # Missing bot permission
    no_perm_bot = _member(1, role_pos=10, perms=discord.Permissions.none())
    with pytest.raises(ModerationPermissionError):
        validate_bot_permissions(no_perm_bot, "ban_members")

    # Self, bot, and owner protections
    with pytest.raises(ModerationPermissionError):
        validate_target_hierarchy(guild, mod, bot_member, mod)
    with pytest.raises(ModerationPermissionError):
        validate_target_hierarchy(guild, mod, bot_member, bot_member)
    with pytest.raises(ModerationPermissionError):
        validate_target_hierarchy(guild, mod, bot_member, owner)

    # Role hierarchy
    with pytest.raises(ModerationPermissionError):
        validate_target_hierarchy(guild, mod, bot_member, high_target)

    # Valid target
    validate_target_hierarchy(guild, mod, bot_member, target)

    # Role management hierarchy
    high_role = MagicMock(spec=discord.Role)
    high_role.is_default = lambda: False
    high_role.managed = False
    high_role.position = 7
    high_role.__le__ = lambda self, other: 7 <= other.position
    with pytest.raises(ModerationPermissionError):
        validate_role_hierarchy(guild, mod, bot_member, high_role)


@pytest.mark.asyncio
async def test_case_concurrency_guild_isolation_and_warnings(tmp_path: Path) -> None:
    db = Database(tmp_path / "mod.db")
    await db.connect()
    await db.initialize()
    svc = ModerationService(db)

    # Concurrent case creation in guild 1
    case_ids = await asyncio.gather(
        svc.create_case(guild_id=1, target_id=10, moderator_id=20, action="kick", reason="r1"),
        svc.create_case(guild_id=1, target_id=11, moderator_id=20, action="ban", reason="r2"),
        svc.create_case(guild_id=1, target_id=12, moderator_id=20, action="timeout", reason="r3", duration_seconds=60),
    )
    assert sorted(case_ids) == [1, 2, 3]

    # Per-guild case_id isolation
    g2_case = await svc.create_case(guild_id=2, target_id=10, moderator_id=20, action="kick", reason="g2")
    assert g2_case == 1

    # Warnings & revocation preserve history
    w_case = await svc.create_warning(guild_id=1, target_id=50, moderator_id=20, reason="spam")
    assert w_case == 4
    active = await svc.get_warnings(1, 50, active_only=True)
    assert len(active) == 1

    revoked = await svc.clear_warnings(1, 50, moderator_id=20)
    assert revoked == 1
    assert len(await svc.get_warnings(1, 50, active_only=True)) == 0
    assert len(await svc.get_warnings(1, 50, active_only=False)) == 1

    # Case lookup
    fetched = await svc.get_case(1, 4)
    assert fetched is not None
    assert fetched["action"] == "warn"

    await db.close()


@pytest.mark.asyncio
async def test_moderation_extension_loading_and_commands(tmp_path: Path) -> None:
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = Database(tmp_path / "ext.db")  # type: ignore[attr-defined]
    await bot.load_extension("tsukina.cogs.general")
    await bot.load_extension("tsukina.cogs.moderation")

    expected_mod = {
        "ban", "unban", "kick", "timeout", "untimeout",
        "warn", "warnings", "clearwarnings",
        "purge", "slowmode", "lock", "unlock",
        "nick", "role", "modlogs", "case",
    }
    loaded_names = {c.name for c in bot.commands}
    assert expected_mod.issubset(loaded_names)
    assert len(loaded_names) == len(expected_mod) + 4  # + about, help, ping, punishment

    await bot.close()


@pytest.mark.asyncio
async def test_prefix_vs_slash_purge_semantics(tmp_path: Path) -> None:
    from tsukina.cogs.moderation.cog import Moderation

    db = Database(tmp_path / "purge.db")
    await db.connect()
    await db.initialize()

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Moderation(bot)

    guild = MagicMock(spec=discord.Guild)
    guild.id = 1
    guild.me = _member(1, role_pos=10, perms=discord.Permissions(manage_messages=True))

    channel = MagicMock(spec=discord.TextChannel)
    channel.id = 55
    channel.name = "general"
    channel.mention = "#general"
    channel.purge = AsyncMock(return_value=[MagicMock() for _ in range(10)])

    # Prefix !purge 10
    ctx_prefix = MagicMock(spec=commands.Context)
    ctx_prefix.guild = guild
    ctx_prefix.author = _member(2, role_pos=5, perms=discord.Permissions(manage_messages=True))
    ctx_prefix.channel = channel
    ctx_prefix.interaction = None
    ctx_prefix.message = MagicMock()
    ctx_prefix.message.id = 9999
    ctx_prefix.message.delete = AsyncMock()
    ctx_prefix.send = AsyncMock()

    await cog.purge.callback(cog, ctx_prefix, 10)
    assert channel.purge.call_args.kwargs["limit"] == 11
    assert channel.purge.call_args.kwargs["check"](MagicMock(id=9999)) is False
    assert channel.purge.call_args.kwargs["check"](MagicMock(id=1234)) is True
    ctx_prefix.message.delete.assert_awaited_once()

    # Slash /purge 10
    channel.purge.reset_mock()
    ctx_slash = MagicMock(spec=commands.Context)
    ctx_slash.guild = guild
    ctx_slash.author = _member(2, role_pos=5, perms=discord.Permissions(manage_messages=True))
    ctx_slash.channel = channel
    ctx_slash.interaction = MagicMock()
    ctx_slash.send = AsyncMock()

    await cog.purge.callback(cog, ctx_slash, 10)
    assert channel.purge.call_args.kwargs["limit"] == 10

    await db.close()
    await bot.close()


@pytest.mark.asyncio
async def test_create_warning_rolls_back_on_failure(tmp_path: Path) -> None:
    db = Database(tmp_path / "rollback.db")
    await db.connect()
    await db.initialize()
    svc = ModerationService(db)

    # Drop moderation_warnings to force failure on the second INSERT
    await db.execute("DROP TABLE moderation_warnings")

    with pytest.raises(Exception):
        await svc.create_warning(guild_id=1, target_id=10, moderator_id=20, reason="test")

    cases = await db.fetchall("SELECT * FROM moderation_cases WHERE guild_id = 1")
    assert len(cases) == 0

    await db.close()


@pytest.mark.asyncio
async def test_confirm_action_view_hardening() -> None:
    from tsukina.ui.views import ConfirmActionView

    view = ConfirmActionView(author_id=100)

    other = MagicMock(spec=discord.Interaction)
    other.user = MagicMock(id=999)
    other.response = MagicMock()
    other.response.send_message = AsyncMock()
    assert await view.interaction_check(other) is False

    owner = MagicMock(spec=discord.Interaction)
    owner.user = MagicMock(id=100)
    owner.response = MagicMock()
    owner.response.edit_message = AsyncMock()
    owner.response.defer = AsyncMock()

    await view.confirm_button.callback(owner)
    assert view.confirmed is True
    assert view.confirm_button.disabled is True
    assert view.cancel_button.disabled is True

    # Second click does not change state or re-edit
    await view.cancel_button.callback(owner)
    assert view.confirmed is True
    owner.response.defer.assert_awaited_once()
