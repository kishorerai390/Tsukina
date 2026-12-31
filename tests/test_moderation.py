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
        "nick", "role", "roleall", "modlogs", "case",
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
    guild.me = _member(
        1,
        role_pos=10,
        perms=discord.Permissions(manage_messages=True, read_message_history=True),
    )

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


def _make_role_for_roleall(
    role_id: int,
    position: int,
    *,
    default: bool = False,
    managed: bool = False,
    perms: discord.Permissions | None = None,
    name: str = "Member",
) -> MagicMock:
    r = MagicMock(
        spec=discord.Role,
        id=role_id,
        position=position,
        managed=managed,
        mention=f"<@&{role_id}>",
        name=name,
        permissions=perms if perms is not None else discord.Permissions.none(),
    )
    r.is_default = lambda: default
    r.__ge__ = lambda self, other: position >= other.position
    r.__le__ = lambda self, other: position <= other.position
    r.__gt__ = lambda self, other: position > other.position
    r.__lt__ = lambda self, other: position < other.position
    return r


def _make_http_exc(status: int, code: int, message: str = "err", headers: dict | None = None) -> discord.HTTPException:
    resp = MagicMock(status=status, reason=message, headers=headers or {})
    exc = discord.HTTPException(resp, message)
    exc.code = code
    return exc


def _make_roleall_ctx(
    guild: MagicMock,
    author: MagicMock,
) -> MagicMock:
    ctx = MagicMock()
    ctx.guild = guild
    ctx.author = author
    ctx.interaction = None
    ctx.defer = AsyncMock()
    ctx.send = AsyncMock()
    ctx.channel = MagicMock(send=AsyncMock())
    return ctx


@pytest.mark.asyncio
async def test_roleall_humans_only_and_validations(monkeypatch: pytest.MonkeyPatch) -> None:
    from tsukina.cogs.moderation.cog import Moderation

    monkeypatch.setattr("tsukina.cogs.moderation.cog.asyncio.sleep", AsyncMock())

    bot = MagicMock()
    bot.db = None
    bot.intents = MagicMock(members=True)
    cog = Moderation(bot)

    role_valid = _make_role_for_roleall(50, position=2)
    role_default = _make_role_for_roleall(1, position=0, default=True, name="@everyone")
    role_managed = _make_role_for_roleall(2, position=2, managed=True, name="BotRole")

    top_role = _make_role_for_roleall(99, position=10, name="Top")
    author = MagicMock(spec=discord.Member, id=100, top_role=top_role)
    author.guild_permissions = discord.Permissions(manage_roles=True)
    bot_member = MagicMock(spec=discord.Member, id=200, top_role=top_role)
    bot_member.guild_permissions = discord.Permissions(manage_roles=True)

    m_bot = MagicMock(spec=discord.Member, id=10, bot=True, roles=[])
    m_bot.add_roles = AsyncMock()
    m_has = MagicMock(spec=discord.Member, id=11, bot=False, roles=[role_valid])
    m_has.add_roles = AsyncMock()
    m_ok = MagicMock(spec=discord.Member, id=12, bot=False, roles=[])
    m_ok.add_roles = AsyncMock()
    m_fail = MagicMock(spec=discord.Member, id=13, bot=False, roles=[])
    m_fail.add_roles = AsyncMock(side_effect=_make_http_exc(500, 0, "server error"))

    guild = MagicMock(spec=discord.Guild, id=1, owner_id=100, me=bot_member, chunked=True, members=[m_bot, m_has, m_ok, m_fail])
    ctx = _make_roleall_ctx(guild, author)

    await cog.roleall.callback(cog, ctx, role_default)
    assert ctx.send.call_args.kwargs["embed"].title == "Invalid Role"

    await cog.roleall.callback(cog, ctx, role_managed)
    assert ctx.send.call_args.kwargs["embed"].title == "Invalid Role"

    await cog.roleall.callback(cog, ctx, role_valid)
    ctx.defer.assert_awaited_once()
    m_bot.add_roles.assert_not_awaited()
    m_has.add_roles.assert_not_awaited()
    m_ok.add_roles.assert_awaited_once()
    m_fail.add_roles.assert_awaited_once()

    summary_embed = ctx.send.call_args.kwargs["embed"]
    assert summary_embed.title == "Bulk Role Assignment Complete"
    desc = summary_embed.description or ""
    assert "**Added:** `1`" in desc
    assert "**Already Had Role:** `1`" in desc
    assert "**Failed:** `1`" in desc
    assert "**Bots Ignored:** `1`" in desc


@pytest.mark.asyncio
async def test_roleall_permission_and_hierarchy_denials() -> None:
    from tsukina.cogs.moderation.cog import Moderation
    from tsukina.services.moderation_service import ModerationPermissionError

    bot = MagicMock()
    bot.db = None
    cog = Moderation(bot)

    low_top = _make_role_for_roleall(90, position=3)
    high_top = _make_role_for_roleall(99, position=10)
    target_role = _make_role_for_roleall(50, position=5)

    # 1. Moderator lacks manage_roles
    no_perm_mod = MagicMock(spec=discord.Member, id=100, top_role=high_top)
    no_perm_mod.guild_permissions = discord.Permissions.none()
    ok_bot = MagicMock(spec=discord.Member, id=200, top_role=high_top)
    ok_bot.guild_permissions = discord.Permissions(manage_roles=True)
    guild = MagicMock(spec=discord.Guild, id=1, owner_id=999, me=ok_bot, members=[])
    with pytest.raises(ModerationPermissionError):
        await cog.roleall.callback(cog, _make_roleall_ctx(guild, no_perm_mod), target_role)

    # 2. Bot lacks manage_roles
    ok_mod = MagicMock(spec=discord.Member, id=100, top_role=high_top)
    ok_mod.guild_permissions = discord.Permissions(manage_roles=True)
    no_perm_bot = MagicMock(spec=discord.Member, id=200, top_role=high_top)
    no_perm_bot.guild_permissions = discord.Permissions.none()
    guild.me = no_perm_bot
    with pytest.raises(ModerationPermissionError):
        await cog.roleall.callback(cog, _make_roleall_ctx(guild, ok_mod), target_role)

    # 3. Role hierarchy violation (bot top role too low)
    low_bot = MagicMock(spec=discord.Member, id=200, top_role=low_top)
    low_bot.guild_permissions = discord.Permissions(manage_roles=True)
    guild.me = low_bot
    with pytest.raises(ModerationPermissionError):
        await cog.roleall.callback(cog, _make_roleall_ctx(guild, ok_mod), target_role)


@pytest.mark.asyncio
async def test_roleall_privileged_role_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    from tsukina.cogs.moderation.cog import Moderation
    from tsukina.ui.views import ConfirmActionView

    monkeypatch.setattr("tsukina.cogs.moderation.cog.asyncio.sleep", AsyncMock())

    db = MagicMock(connection=object(), log_audit=AsyncMock())
    bot = MagicMock(db=db, intents=MagicMock(members=True))
    cog = Moderation(bot)

    admin_role = _make_role_for_roleall(50, position=2, perms=discord.Permissions(administrator=True))
    top_role = _make_role_for_roleall(99, position=10)
    author = MagicMock(spec=discord.Member, id=100, top_role=top_role)
    author.guild_permissions = discord.Permissions(manage_roles=True)
    bot_member = MagicMock(spec=discord.Member, id=200, top_role=top_role)
    bot_member.guild_permissions = discord.Permissions(manage_roles=True)
    m_ok = MagicMock(spec=discord.Member, id=12, bot=False, roles=[])
    m_ok.add_roles = AsyncMock()
    guild = MagicMock(spec=discord.Guild, id=1, owner_id=100, me=bot_member, chunked=True, members=[m_ok])

    # Declined confirmation aborts before defer/assign
    ctx_cancel = _make_roleall_ctx(guild, author)
    orig_wait = ConfirmActionView.wait

    async def _decline(self):
        self.confirmed = False

    monkeypatch.setattr(ConfirmActionView, "wait", _decline)
    await cog.roleall.callback(cog, ctx_cancel, admin_role)
    m_ok.add_roles.assert_not_awaited()
    assert ctx_cancel.send.call_args.kwargs["embed"].title == "Cancelled"

    # Accepted confirmation proceeds
    async def _accept(self):
        self.confirmed = True

    monkeypatch.setattr(ConfirmActionView, "wait", _accept)
    ctx_ok = _make_roleall_ctx(guild, author)
    await cog.roleall.callback(cog, ctx_ok, admin_role)
    m_ok.add_roles.assert_awaited_once()
    monkeypatch.setattr(ConfirmActionView, "wait", orig_wait)


@pytest.mark.asyncio
async def test_roleall_fatal_errors_departed_and_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    from tsukina.cogs.moderation.cog import Moderation

    monkeypatch.setattr("tsukina.cogs.moderation.cog.asyncio.sleep", AsyncMock())

    db = MagicMock(connection=object(), log_audit=AsyncMock())
    bot = MagicMock(db=db, intents=MagicMock(members=True))
    cog = Moderation(bot)

    role = _make_role_for_roleall(50, position=2)
    top_role = _make_role_for_roleall(99, position=10)
    author = MagicMock(spec=discord.Member, id=100, top_role=top_role)
    author.guild_permissions = discord.Permissions(manage_roles=True)
    bot_member = MagicMock(spec=discord.Member, id=200, top_role=top_role)
    bot_member.guild_permissions = discord.Permissions(manage_roles=True)

    # 1. Deleted role (10011) aborts immediately without calling remaining members
    m1 = MagicMock(spec=discord.Member, id=1, bot=False, roles=[], add_roles=AsyncMock(side_effect=_make_http_exc(404, 10011, "Unknown Role")))
    m2 = MagicMock(spec=discord.Member, id=2, bot=False, roles=[], add_roles=AsyncMock())
    guild = MagicMock(spec=discord.Guild, id=1, owner_id=100, me=bot_member, chunked=True, members=[m1, m2])
    ctx = _make_roleall_ctx(guild, author)
    await cog.roleall.callback(cog, ctx, role)
    m2.add_roles.assert_not_awaited()
    assert "aborted_role_deleted" in (ctx.send.call_args.kwargs["embed"].description or "")

    # 2. Bot permission loss (50013) aborts immediately
    m1.add_roles = AsyncMock(side_effect=_make_http_exc(403, 50013, "Missing Permissions"))
    m2.add_roles = AsyncMock()
    ctx2 = _make_roleall_ctx(guild, author)
    await cog.roleall.callback(cog, ctx2, role)
    m2.add_roles.assert_not_awaited()
    assert "aborted_missing_permissions" in (ctx2.send.call_args.kwargs["embed"].description or "")

    # 3. Departed member (10007) does NOT abort; rate limit (429) retries once and succeeds
    m1.add_roles = AsyncMock(side_effect=_make_http_exc(404, 10007, "Unknown Member"))
    m2.add_roles = AsyncMock(side_effect=[_make_http_exc(429, 0, "rate limited", headers={"Retry-After": "0.1"}), None])
    ctx3 = _make_roleall_ctx(guild, author)
    await cog.roleall.callback(cog, ctx3, role)
    desc3 = ctx3.send.call_args.kwargs["embed"].description or ""
    assert "**Departed:** `1`" in desc3
    assert "**Added:** `1`" in desc3
    assert "**Status:** `completed`" in desc3


@pytest.mark.asyncio
async def test_roleall_webhook_expiry_db_failure_cancel_chunk_and_cooldown(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    from tsukina.cogs.moderation.cog import Moderation
    from tsukina.core.cooldowns import CooldownManager
    from tsukina.core.errors import CommandCooldownError

    monkeypatch.setattr("tsukina.cogs.moderation.cog.asyncio.sleep", AsyncMock())

    # DB logging raises -> must NOT break command summary
    db = MagicMock(connection=object(), log_audit=AsyncMock(side_effect=RuntimeError("db down")))
    bot = MagicMock(db=db, intents=MagicMock(members=True))
    cog = Moderation(bot)

    role = _make_role_for_roleall(50, position=2)
    top_role = _make_role_for_roleall(99, position=10)
    author = MagicMock(spec=discord.Member, id=100, top_role=top_role)
    author.guild_permissions = discord.Permissions(manage_roles=True)
    bot_member = MagicMock(spec=discord.Member, id=200, top_role=top_role)
    bot_member.guild_permissions = discord.Permissions(manage_roles=True)

    # Large member collection + unchunked guild -> calls chunk()
    large_members = [MagicMock(spec=discord.Member, id=i, bot=False, roles=[], add_roles=AsyncMock()) for i in range(1, 51)]
    guild = MagicMock(spec=discord.Guild, id=1, owner_id=100, me=bot_member, chunked=False, chunk=AsyncMock(), members=large_members)

    # Expired interaction webhook falls back to ctx.channel.send
    ctx = _make_roleall_ctx(guild, author)
    ctx.send = AsyncMock(side_effect=_make_http_exc(404, 10062, "Unknown Interaction"))
    await cog.roleall.callback(cog, ctx, role)
    guild.chunk.assert_awaited_once()
    ctx.channel.send.assert_awaited_once()
    assert "**Added:** `50`" in (ctx.channel.send.call_args.kwargs["embed"].description or "")

    # Cancellation re-raises CancelledError AND logs partial audit entry
    db.log_audit = AsyncMock()
    m_cancel = MagicMock(spec=discord.Member, id=1, bot=False, roles=[], add_roles=AsyncMock(side_effect=asyncio.CancelledError()))
    guild_c = MagicMock(spec=discord.Guild, id=2, owner_id=100, me=bot_member, chunked=True, members=[m_cancel])
    with pytest.raises(asyncio.CancelledError):
        await cog.roleall.callback(cog, _make_roleall_ctx(guild_c, author), role)
    db.log_audit.assert_awaited_once()
    assert "status=cancelled" in db.log_audit.call_args.args[3]

    # Cooldown enforcement
    cm = CooldownManager()
    assert cm.check_and_trigger("roleall", "guild", 1, rate=1, per=30.0) == 0.0
    with pytest.raises(CommandCooldownError):
        cm.check_and_trigger("roleall", "guild", 1, rate=1, per=30.0)


@pytest.mark.asyncio
async def test_roleall_slash_and_prefix_confirmation_defer_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    from tsukina.cogs.moderation.cog import Moderation
    from tsukina.ui.views import ConfirmActionView

    monkeypatch.setattr("tsukina.cogs.moderation.cog.asyncio.sleep", AsyncMock())

    db = MagicMock(connection=object(), log_audit=AsyncMock())
    bot = MagicMock(db=db, intents=MagicMock(members=True))
    cog = Moderation(bot)

    admin_role = _make_role_for_roleall(50, position=2, perms=discord.Permissions(manage_roles=True))
    top_role = _make_role_for_roleall(99, position=10)
    author = MagicMock(spec=discord.Member, id=100, top_role=top_role)
    author.guild_permissions = discord.Permissions(manage_roles=True)
    bot_member = MagicMock(spec=discord.Member, id=200, top_role=top_role)
    bot_member.guild_permissions = discord.Permissions(manage_roles=True)
    m_ok = MagicMock(spec=discord.Member, id=12, bot=False, roles=[], add_roles=AsyncMock())
    guild = MagicMock(spec=discord.Guild, id=1, owner_id=100, me=bot_member, chunked=True, members=[m_ok])

    async def _accept(self):
        self.confirmed = True

    monkeypatch.setattr(ConfirmActionView, "wait", _accept)

    # 1. Slash command: interaction.response.is_done() is True after confirmation -> MUST NOT call ctx.defer()
    ctx_slash = _make_roleall_ctx(guild, author)
    ctx_slash.interaction = MagicMock()
    ctx_slash.interaction.response = MagicMock(is_done=MagicMock(return_value=True))
    await cog.roleall.callback(cog, ctx_slash, admin_role)
    ctx_slash.defer.assert_not_awaited()
    m_ok.add_roles.assert_awaited_once()

    # 2. Prefix command: ctx.interaction is None -> MUST call ctx.defer()
    m_ok.add_roles.reset_mock()
    ctx_prefix = _make_roleall_ctx(guild, author)
    ctx_prefix.interaction = None
    await cog.roleall.callback(cog, ctx_prefix, admin_role)
    ctx_prefix.defer.assert_awaited_once()
    m_ok.add_roles.assert_awaited_once()


@pytest.mark.asyncio
async def test_roleall_fatal_errors_during_429_retry_and_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    from tsukina.cogs.moderation.cog import Moderation

    monkeypatch.setattr("tsukina.cogs.moderation.cog.asyncio.sleep", AsyncMock())

    db = MagicMock(connection=object(), log_audit=AsyncMock())
    bot = MagicMock(db=db, intents=MagicMock(members=True))
    cog = Moderation(bot)

    role = _make_role_for_roleall(50, position=2)
    top_role = _make_role_for_roleall(99, position=10)
    author = MagicMock(spec=discord.Member, id=100, top_role=top_role)
    author.guild_permissions = discord.Permissions(manage_roles=True)
    bot_member = MagicMock(spec=discord.Member, id=200, top_role=top_role)
    bot_member.guild_permissions = discord.Permissions(manage_roles=True)

    # 1. Fatal 10011 (role deleted) during 429 retry aborts immediately & preserves counts
    m1 = MagicMock(spec=discord.Member, id=1, bot=False, roles=[], add_roles=AsyncMock())
    m2 = MagicMock(
        spec=discord.Member,
        id=2,
        bot=False,
        roles=[],
        add_roles=AsyncMock(side_effect=[
            _make_http_exc(429, 0, "rate limited", headers={"Retry-After": "0.1"}),
            _make_http_exc(404, 10011, "Unknown Role"),
        ]),
    )
    m3 = MagicMock(spec=discord.Member, id=3, bot=False, roles=[], add_roles=AsyncMock())
    guild = MagicMock(spec=discord.Guild, id=1, owner_id=100, me=bot_member, chunked=True, members=[m1, m2, m3])

    ctx1 = _make_roleall_ctx(guild, author)
    await cog.roleall.callback(cog, ctx1, role)
    m3.add_roles.assert_not_awaited()
    desc1 = ctx1.send.call_args.kwargs["embed"].description or ""
    assert "**Status:** `aborted_role_deleted`" in desc1
    assert "**Added:** `1`" in desc1
    assert "**Failed:** `0`" in desc1
    assert "**Remaining:** `2`" in desc1

    # 2. Fatal 50013 (missing permissions) during 429 retry aborts immediately & preserves counts
    m1.add_roles = AsyncMock()
    m2.add_roles = AsyncMock(side_effect=[
        _make_http_exc(429, 0, "rate limited", headers={"Retry-After": "0.1"}),
        _make_http_exc(403, 50013, "Missing Permissions"),
    ])
    m3.add_roles = AsyncMock()
    ctx2 = _make_roleall_ctx(guild, author)
    await cog.roleall.callback(cog, ctx2, role)
    m3.add_roles.assert_not_awaited()
    desc2 = ctx2.send.call_args.kwargs["embed"].description or ""
    assert "**Status:** `aborted_missing_permissions`" in desc2
    assert "**Added:** `1`" in desc2
    assert "**Failed:** `0`" in desc2
    assert "**Remaining:** `2`" in desc2

    # 3. Departed member (10007) during 429 retry continues to next member
    m1.add_roles = AsyncMock()
    m2.add_roles = AsyncMock(side_effect=[
        _make_http_exc(429, 0, "rate limited", headers={"Retry-After": "0.1"}),
        _make_http_exc(404, 10007, "Unknown Member"),
    ])
    m3.add_roles = AsyncMock()
    ctx3 = _make_roleall_ctx(guild, author)
    await cog.roleall.callback(cog, ctx3, role)
    m3.add_roles.assert_awaited_once()
    desc3 = ctx3.send.call_args.kwargs["embed"].description or ""
    assert "**Status:** `completed`" in desc3
    assert "**Added:** `2`" in desc3
    assert "**Departed:** `1`" in desc3
    assert "**Remaining:** `0`" in desc3


def _make_purge_ctx(
    channel: MagicMock,
    *,
    author_perms: discord.Permissions | None = None,
    bot_perms: discord.Permissions | None = None,
    author_id: int = 10,
    owner_id: int = 999,
    is_slash: bool = True,
    response_done: bool = False,
) -> MagicMock:
    guild = MagicMock(spec=discord.Guild, id=1, owner_id=owner_id)
    default_bot_perms = discord.Permissions(manage_messages=True, read_message_history=True)
    guild.me = _member(2, role_pos=10, perms=bot_perms if bot_perms is not None else default_bot_perms)
    author = _member(author_id, role_pos=5, perms=author_perms if author_perms is not None else discord.Permissions(manage_messages=True))
    ctx = MagicMock(spec=commands.Context)
    ctx.guild = guild
    ctx.author = author
    ctx.channel = channel
    ctx.send = AsyncMock()
    ctx.defer = AsyncMock()
    if is_slash:
        ctx.interaction = MagicMock()
        ctx.interaction.response.is_done = MagicMock(return_value=response_done)
        ctx.message = None
    else:
        ctx.interaction = None
        msg = MagicMock(spec=discord.Message, id=999, delete=AsyncMock())
        ctx.message = msg
    return ctx


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "channel_spec,channel_name",
    [
        (discord.TextChannel, "general"),
        (discord.VoiceChannel, "Fun Voice"),
        (discord.StageChannel, "Stage Chat"),
        (discord.Thread, "discussion-thread"),
    ],
)
async def test_purge_supported_channel_types(channel_spec: type, channel_name: str) -> None:
    from tsukina.cogs.moderation.cog import Moderation

    cog = Moderation(MagicMock())
    cog._record_case_safe = AsyncMock(return_value=42)

    channel = MagicMock(spec=channel_spec, id=12345)
    channel.name = channel_name
    channel.mention = f"<#{channel.id}>"
    channel.purge = AsyncMock(return_value=[MagicMock(), MagicMock(), MagicMock()])

    # Slash invocation
    slash_ctx = _make_purge_ctx(channel, is_slash=True)
    await cog.purge.callback(cog, slash_ctx, 3)
    channel.purge.assert_awaited_once_with(limit=3)
    embed = slash_ctx.send.call_args.kwargs["embed"]
    assert embed.title == "Messages Purged"
    assert "3" in (embed.description or "")
    assert "Case #42" in (embed.description or "")

    # Prefix invocation
    channel.purge.reset_mock()
    prefix_ctx = _make_purge_ctx(channel, is_slash=False)
    await cog.purge.callback(cog, prefix_ctx, 5)
    channel.purge.assert_awaited_once()
    call_kwargs = channel.purge.call_args.kwargs
    assert call_kwargs["limit"] == 6
    check_fn = call_kwargs["check"]
    assert check_fn(MagicMock(id=100)) is True
    assert check_fn(MagicMock(id=999)) is False
    prefix_ctx.message.delete.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "channel_spec",
    [discord.CategoryChannel, discord.DMChannel, discord.ForumChannel],
)
async def test_purge_rejects_unsupported_channels(channel_spec: type) -> None:
    from tsukina.cogs.moderation.cog import Moderation

    cog = Moderation(MagicMock())
    channel = MagicMock(spec=channel_spec, id=555)
    channel.purge = AsyncMock()

    ctx = _make_purge_ctx(channel)
    await cog.purge.callback(cog, ctx, 5)
    channel.purge.assert_not_awaited()
    embed = ctx.send.call_args.kwargs["embed"]
    assert embed.title == "Unsupported Channel"


@pytest.mark.asyncio
async def test_purge_permissions_and_amount_validation() -> None:
    from tsukina.cogs.moderation.cog import Moderation

    cog = Moderation(MagicMock())
    channel = MagicMock(spec=discord.VoiceChannel, id=777)
    channel.name = "Fun Voice"
    channel.mention = "<#777>"
    channel.purge = AsyncMock()

    # Missing user permission
    ctx_no_user = _make_purge_ctx(channel, author_perms=discord.Permissions.none())
    with pytest.raises(ModerationPermissionError):
        await cog.purge.callback(cog, ctx_no_user, 5)
    channel.purge.assert_not_awaited()

    # Missing bot permission
    ctx_no_bot = _make_purge_ctx(channel, bot_perms=discord.Permissions.none())
    with pytest.raises(ModerationPermissionError):
        await cog.purge.callback(cog, ctx_no_bot, 5)
    channel.purge.assert_not_awaited()

    # Invalid amounts
    for bad_amount in (0, -1, 101):
        ctx_bad = _make_purge_ctx(channel)
        await cog.purge.callback(cog, ctx_bad, bad_amount)
        assert ctx_bad.send.call_args.kwargs["embed"].title == "Invalid Amount"
    channel.purge.assert_not_awaited()


@pytest.mark.asyncio
async def test_purge_api_errors_and_14_day_limit() -> None:
    from tsukina.cogs.moderation.cog import Moderation

    cog = Moderation(MagicMock())
    channel = MagicMock(spec=discord.VoiceChannel, id=888)
    channel.name = "Fun Voice"
    channel.mention = "<#888>"

    # 1. Discord Forbidden (e.g. missing Read Message History or Manage Messages in voice chat)
    forbidden = discord.Forbidden(MagicMock(status=403, reason="Forbidden"), "Missing Permissions")
    channel.purge = AsyncMock(side_effect=forbidden)
    ctx_forbidden = _make_purge_ctx(channel)
    await cog.purge.callback(cog, ctx_forbidden, 5)
    assert ctx_forbidden.send.call_args.kwargs["embed"].title == "Missing Permissions"

    # 2. Messages older than 14 days (HTTP 400 code 50034)
    old_exc = _make_http_exc(400, 50034, "You can only bulk delete messages that are under 14 days old.")
    channel.purge = AsyncMock(side_effect=old_exc)
    ctx_old = _make_purge_ctx(channel)
    await cog.purge.callback(cog, ctx_old, 5)
    assert ctx_old.send.call_args.kwargs["embed"].title == "Messages Too Old"

    # 3. Generic HTTPException
    api_exc = _make_http_exc(500, 0, "Internal Server Error")
    channel.purge = AsyncMock(side_effect=api_exc)
    ctx_api = _make_purge_ctx(channel)
    await cog.purge.callback(cog, ctx_api, 5)
    assert ctx_api.send.call_args.kwargs["embed"].title == "Purge Failed"


@pytest.mark.asyncio
async def test_purge_channel_level_permission_overwrites_and_owner_exemption() -> None:
    from tsukina.cogs.moderation.cog import Moderation

    cog = Moderation(MagicMock())
    cog._record_case_safe = AsyncMock(return_value=99)

    channel = MagicMock(spec=discord.VoiceChannel, id=901)
    channel.name = "Fun Voice"
    channel.mention = "<#901>"
    channel.purge = AsyncMock(return_value=[MagicMock()])

    # 1. Guild-level Manage Messages, but channel overwrite denies Manage Messages for moderator
    ctx_mod_denied = _make_purge_ctx(
        channel,
        author_perms=discord.Permissions(manage_messages=True),
        bot_perms=discord.Permissions(manage_messages=True, read_message_history=True),
    )
    channel.permissions_for = lambda m: (
        discord.Permissions.none()
        if m.id == ctx_mod_denied.author.id
        else discord.Permissions(manage_messages=True, read_message_history=True)
    )
    with pytest.raises(ModerationPermissionError, match="Manage Messages"):
        await cog.purge.callback(cog, ctx_mod_denied, 5)
    channel.purge.assert_not_awaited()

    # 2. Bot has Manage Messages at guild level, but channel overwrite denies Read Message History
    ctx_bot_no_history = _make_purge_ctx(
        channel,
        author_perms=discord.Permissions(manage_messages=True),
        bot_perms=discord.Permissions(manage_messages=True, read_message_history=True),
    )
    channel.permissions_for = lambda m: (
        discord.Permissions(manage_messages=True)
        if m.id == ctx_bot_no_history.guild.me.id
        else discord.Permissions(manage_messages=True)
    )
    with pytest.raises(ModerationPermissionError, match="Read Message History"):
        await cog.purge.callback(cog, ctx_bot_no_history, 5)
    channel.purge.assert_not_awaited()

    # 3. Bot missing BOTH Manage Messages and Read Message History in channel
    ctx_bot_none = _make_purge_ctx(channel)
    channel.permissions_for = lambda m: (
        discord.Permissions.none()
        if m.id == ctx_bot_none.guild.me.id
        else discord.Permissions(manage_messages=True)
    )
    with pytest.raises(ModerationPermissionError, match="Manage Messages, Read Message History"):
        await cog.purge.callback(cog, ctx_bot_none, 5)
    channel.purge.assert_not_awaited()

    # 4. Moderator has NO guild-level perm, but channel overwrite GRANTS Manage Messages -> allowed
    ctx_mod_granted = _make_purge_ctx(channel, author_perms=discord.Permissions.none())
    channel.permissions_for = lambda m: discord.Permissions(manage_messages=True, read_message_history=True)
    await cog.purge.callback(cog, ctx_mod_granted, 2)
    channel.purge.assert_awaited_once_with(limit=2)

    # 5. Server owner exempted even if channel overwrite denies Manage Messages
    channel.purge.reset_mock()
    ctx_owner = _make_purge_ctx(channel, author_id=999, owner_id=999, author_perms=discord.Permissions.none())
    channel.permissions_for = lambda m: (
        discord.Permissions.none()
        if m.id == ctx_owner.author.id
        else discord.Permissions(manage_messages=True, read_message_history=True)
    )
    await cog.purge.callback(cog, ctx_owner, 2)
    channel.purge.assert_awaited_once_with(limit=2)


@pytest.mark.asyncio
async def test_purge_slash_defer_behavior() -> None:
    from tsukina.cogs.moderation.cog import Moderation

    cog = Moderation(MagicMock())
    cog._record_case_safe = AsyncMock(return_value=7)

    channel = MagicMock(spec=discord.VoiceChannel, id=902)
    channel.name = "Fun Voice"
    channel.mention = "<#902>"
    channel.permissions_for = lambda m: discord.Permissions(manage_messages=True, read_message_history=True)
    channel.purge = AsyncMock(return_value=[MagicMock()])

    # Slash command with response not yet done -> defers once before purge
    ctx_slash = _make_purge_ctx(channel, is_slash=True, response_done=False)
    await cog.purge.callback(cog, ctx_slash, 2)
    ctx_slash.defer.assert_awaited_once()
    channel.purge.assert_awaited_once_with(limit=2)

    # Slash command already responded/deferred -> does not double defer
    channel.purge.reset_mock()
    ctx_slash_done = _make_purge_ctx(channel, is_slash=True, response_done=True)
    await cog.purge.callback(cog, ctx_slash_done, 2)
    ctx_slash_done.defer.assert_not_awaited()
    channel.purge.assert_awaited_once_with(limit=2)

    # Prefix command -> never calls interaction defer
    channel.purge.reset_mock()
    ctx_prefix = _make_purge_ctx(channel, is_slash=False)
    await cog.purge.callback(cog, ctx_prefix, 2)
    ctx_prefix.defer.assert_not_awaited()
    channel.purge.assert_awaited_once()


@pytest.mark.asyncio
async def test_purge_exercises_discord_py_purge_helper_old_message_fallback() -> None:
    import time

    from tsukina.cogs.moderation.cog import Moderation

    cog = Moderation(MagicMock())
    cog._record_case_safe = AsyncMock(return_value=11)

    now_ms = int(time.time() * 1000)
    discord_epoch_ms = 1420070400000

    def _snowflake(age_days: int, offset: int = 0) -> int:
        ts_ms = now_ms - age_days * 24 * 60 * 60 * 1000
        return ((ts_ms - discord_epoch_ms) << 22) + offset

    def _msg(msg_id: int) -> MagicMock:
        m = MagicMock(spec=discord.Message, id=msg_id)
        m.type = discord.MessageType.default
        m.delete = AsyncMock()
        return m

    recent_1 = _msg(_snowflake(1, 1))
    recent_2 = _msg(_snowflake(1, 2))
    old_1 = _msg(_snowflake(20, 1))

    async def _fake_history(**kwargs):
        for item in (recent_1, recent_2, old_1):
            yield item

    channel = MagicMock(spec=discord.VoiceChannel, id=903)
    channel.name = "Fun Voice"
    channel.mention = "<#903>"
    channel.permissions_for = lambda m: discord.Permissions(manage_messages=True, read_message_history=True)
    channel.history = _fake_history
    channel.delete_messages = AsyncMock()

    async def _real_purge(**kwargs):
        return await discord.abc._purge_helper(channel, **kwargs)

    channel.purge = _real_purge

    ctx = _make_purge_ctx(channel, is_slash=True, response_done=False)
    await cog.purge.callback(cog, ctx, 3)

    ctx.defer.assert_awaited_once()
    # Two recent messages (< 14 days) bulk-deleted together
    channel.delete_messages.assert_awaited_once_with([recent_1, recent_2], reason=None)
    # Old message (>= 14 days) falls back to single delete
    old_1.delete.assert_awaited_once()
    embed = ctx.send.call_args.kwargs["embed"]
    assert embed.title == "Messages Purged"
    assert "**3**" in (embed.description or "")
