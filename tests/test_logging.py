"""Comprehensive tests for Tsukina's server logging system."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from tsukina.cogs.logging.cog import Logging
from tsukina.cogs.moderation.cog import Moderation
from tsukina.core.errors import InsufficientAccessError
from tsukina.database import Database
from tsukina.services.logging_service import LOG_CATEGORIES, LoggingService, normalize_category


def _make_guild(guild_id: int = 1, *, log_channel: MagicMock | None = None) -> MagicMock:
    guild = MagicMock(spec=discord.Guild, id=guild_id, name="Test Guild", member_count=42, owner_id=999)
    bot_member = MagicMock(spec=discord.Member, id=2)
    guild.me = bot_member
    guild.get_channel = MagicMock(return_value=log_channel)
    return guild


def _make_log_channel(
    channel_id: int = 500,
    *,
    send_messages: bool = True,
    embed_links: bool = True,
) -> MagicMock:
    ch = MagicMock(spec=discord.TextChannel, id=channel_id, name="server-logs", mention=f"<#{channel_id}>")
    ch.send = AsyncMock()
    ch.permissions_for = MagicMock(
        return_value=discord.Permissions(send_messages=send_messages, embed_links=embed_links)
    )
    return ch


def _make_member(uid: int = 10, *, bot: bool = False, guild: MagicMock | None = None) -> MagicMock:
    m = MagicMock(spec=discord.Member, id=uid, bot=bot, mention=f"<@{uid}>", name=f"user{uid}")
    m.guild = guild or _make_guild()
    m.created_at = datetime(2024, 1, 1, tzinfo=timezone.utc)
    m.guild_permissions = discord.Permissions.none()
    return m


@pytest.mark.asyncio
async def test_logging_service_crud_allowlist_and_reset(tmp_path: Path) -> None:
    db = Database(tmp_path / "logging_crud.db")
    await db.connect()
    await db.initialize()
    svc = LoggingService(db)

    # Defaults
    cfg = await svc.get_config(1)
    assert cfg.enabled is False
    assert cfg.default_channel_id is None
    assert cfg.is_category_enabled("message_edit") is False

    # Enable & set default + explicit channel
    await svc.set_enabled(1, True)
    await svc.set_channel(1, "default", 100)
    await svc.set_channel(1, "moderation", 200)
    cfg = await svc.get_config(1)
    assert cfg.enabled is True
    assert cfg.get_channel_id("message_edit") == 100
    assert cfg.get_channel_id("moderation") == 200

    # Toggle category off then back on
    new_state, cfg = await svc.toggle_category(1, "voice")
    assert new_state is False
    assert cfg.is_category_enabled("voice") is False
    new_state, cfg = await svc.toggle_category(1, "voice")
    assert new_state is True
    assert cfg.is_category_enabled("voice") is True

    # Invalid category and SQL column allowlist rejected
    with pytest.raises(ValueError, match="Invalid logging category"):
        normalize_category("nonexistent")
    with pytest.raises(ValueError, match="Invalid logging category"):
        await svc.set_channel(1, "bad_cat", 300)
    with pytest.raises(ValueError, match="Invalid logging config field"):
        await svc.update_config(1, **{"enabled = 1; DROP TABLE logging_configs; --": 1})

    # Reset clears config
    await svc.reset_config(1)
    after = await svc.get_config(1)
    assert after.enabled is False
    assert after.default_channel_id is None

    await db.close()


@pytest.mark.asyncio
async def test_logging_cache_hits_ttl_lru_and_stale_in_flight_read(tmp_path: Path) -> None:
    db = Database(tmp_path / "logging_cache.db")
    await db.connect()
    await db.initialize()

    clock = [100.0]
    svc = LoggingService(db, cache_ttl=5.0, max_cache_entries=2, now_fn=lambda: clock[0])

    original_fetchone = db.fetchone
    fetch_count = 0

    async def counted_fetchone(query: str, parameters=()):
        nonlocal fetch_count
        fetch_count += 1
        return await original_fetchone(query, parameters)

    db.fetchone = counted_fetchone  # type: ignore[method-assign]

    # Hit / miss
    c1 = await svc.get_config(1)
    c2 = await svc.get_config(1)
    assert c1 is c2
    assert fetch_count == 1

    # TTL expiration triggers refresh
    clock[0] = 106.0
    await svc.get_config(1)
    assert fetch_count == 2

    # LRU eviction keeps max_cache_entries=2
    await svc.get_config(2)
    await svc.get_config(3)
    assert len(svc._config_cache) == 2
    assert 1 not in svc._config_cache

    # Stale in-flight read must NOT overwrite cache after update_config invalidates epoch
    read_started = asyncio.Event()
    allow_finish = asyncio.Event()
    intercepted = False

    async def delayed_fetchone(query: str, parameters=()):
        nonlocal intercepted
        if not intercepted and "FROM logging_configs" in query and parameters == (42,):
            intercepted = True
            row = await original_fetchone(query, parameters)
            read_started.set()
            await allow_finish.wait()
            return row
        return await original_fetchone(query, parameters)

    db.fetchone = delayed_fetchone  # type: ignore[method-assign]
    in_flight = asyncio.create_task(svc.get_config(42))
    await read_started.wait()
    await svc.set_enabled(42, True)
    allow_finish.set()
    await in_flight

    assert (await svc.get_config(42)).enabled is True
    assert isinstance(svc._config_cache_version, int)

    await db.close()


@pytest.mark.asyncio
async def test_logging_rollback_and_cancellation_safety(tmp_path: Path) -> None:
    db = Database(tmp_path / "logging_tx.db")
    await db.connect()
    await db.initialize()
    svc = LoggingService(db)
    await svc.set_enabled(1, True)

    assert db.connection is not None
    orig_commit = db.connection.commit
    orig_rollback = db.connection.rollback
    rollback_calls = 0

    async def tracking_rollback():
        nonlocal rollback_calls
        rollback_calls += 1
        await orig_rollback()

    async def fail_commit():
        raise RuntimeError("commit failed")

    async def cancel_commit():
        raise asyncio.CancelledError()

    db.connection.rollback = tracking_rollback  # type: ignore[method-assign]

    db.connection.commit = fail_commit  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="commit failed"):
        await svc.set_channel(1, "default", 999)
    assert rollback_calls == 1
    assert not db._lock.locked()

    db.connection.commit = cancel_commit  # type: ignore[method-assign]
    with pytest.raises(asyncio.CancelledError):
        await svc.reset_config(1)
    assert rollback_calls == 2
    assert not db._lock.locked()

    # Restore and confirm previous committed state stayed intact
    db.connection.commit = orig_commit  # type: ignore[method-assign]
    db.connection.rollback = orig_rollback  # type: ignore[method-assign]
    cfg = await svc.get_config(1)
    assert cfg.enabled is True
    assert cfg.default_channel_id is None

    await db.close()


@pytest.mark.asyncio
async def test_logging_all_nine_event_categories_dedup_and_noise_filtering(tmp_path: Path) -> None:
    db = Database(tmp_path / "logging_events.db")
    await db.connect()
    await db.initialize()
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Logging(bot)
    await cog.service.set_enabled(1, True)
    await cog.service.set_channel(1, "default", 500)

    log_ch = _make_log_channel(500)
    guild = _make_guild(1, log_channel=log_ch)
    member = _make_member(10, guild=guild)
    text_ch = MagicMock(spec=discord.TextChannel, id=100, name="general", mention="<#100>", guild=guild, category_id=None, topic="a", slowmode_delay=0)

    # 1. Message edit (including truncation & duplicate suppression & bot skip)
    long_text = "x" * 2000
    before_msg = MagicMock(spec=discord.Message, id=1, guild=guild, author=member, channel=text_ch, webhook_id=None, content="old", jump_url="https://discord.com/1")
    after_msg = MagicMock(spec=discord.Message, id=1, guild=guild, author=member, channel=text_ch, webhook_id=None, content=long_text, jump_url="https://discord.com/1")
    await cog.on_message_edit(before_msg, after_msg)
    await cog.on_message_edit(before_msg, after_msg)  # duplicate within TTL -> skipped
    assert log_ch.send.await_count == 1
    sent_embed = log_ch.send.call_args.kwargs["embed"]
    assert sent_embed.title == "Message Edited"
    assert len(sent_embed.fields[1].value) <= 1024
    am = log_ch.send.call_args.kwargs["allowed_mentions"]
    assert am.everyone is False and am.users is False and am.roles is False and am.replied_user is False

    # Bot message edit ignored
    bot_msg = MagicMock(spec=discord.Message, id=2, guild=guild, author=_make_member(99, bot=True), channel=text_ch, webhook_id=None, content="bot")
    await cog.on_message_edit(before_msg, bot_msg)
    assert log_ch.send.await_count == 1

    # 2. Message delete
    del_msg = MagicMock(spec=discord.Message, id=3, guild=guild, author=member, channel=text_ch, webhook_id=None, content="bye", attachments=[])
    await cog.on_message_delete(del_msg)
    assert log_ch.send.call_args.kwargs["embed"].title == "Message Deleted"

    # 3 & 4. Member join & leave
    await cog.on_member_join(member)
    assert log_ch.send.call_args.kwargs["embed"].title == "Member Joined"
    await cog.on_member_remove(member)
    assert log_ch.send.call_args.kwargs["embed"].title == "Member Left"

    # 5. Ban & unban
    await cog.on_member_ban(guild, member)
    assert log_ch.send.call_args.kwargs["embed"].title == "Member Banned"
    await cog.on_member_unban(guild, member)
    assert log_ch.send.call_args.kwargs["embed"].title == "Member Unbanned"

    # 6. Role create / delete / update
    role_before = MagicMock(spec=discord.Role, id=50, name="Old", mention="<@&50>", guild=guild, color=discord.Color.default(), permissions=discord.Permissions.none(), hoist=False, mentionable=False)
    role_after = MagicMock(spec=discord.Role, id=50, name="New", mention="<@&50>", guild=guild, color=discord.Color.default(), permissions=discord.Permissions.none(), hoist=False, mentionable=False)
    await cog.on_guild_role_create(role_after)
    assert log_ch.send.call_args.kwargs["embed"].title == "Role Created"
    await cog.on_guild_role_delete(role_after)
    assert log_ch.send.call_args.kwargs["embed"].title == "Role Deleted"
    await cog.on_guild_role_update(role_before, role_after)
    assert log_ch.send.call_args.kwargs["embed"].title == "Role Updated"

    # 7. Channel create / delete / update
    ch_after = MagicMock(spec=discord.TextChannel, id=100, name="general-2", mention="<#100>", guild=guild, category_id=None, topic="a", slowmode_delay=0)
    await cog.on_guild_channel_create(text_ch)
    assert log_ch.send.call_args.kwargs["embed"].title == "Channel Created"
    await cog.on_guild_channel_delete(text_ch)
    assert log_ch.send.call_args.kwargs["embed"].title == "Channel Deleted"
    await cog.on_guild_channel_update(text_ch, ch_after)
    assert log_ch.send.call_args.kwargs["embed"].title == "Channel Updated"

    # 8. Voice join / move / leave
    vc1 = MagicMock(spec=discord.VoiceChannel, id=701, mention="<#701>")
    vc2 = MagicMock(spec=discord.VoiceChannel, id=702, mention="<#702>")
    vs_none = MagicMock(spec=discord.VoiceState, channel=None, mute=False, deaf=False)
    vs1 = MagicMock(spec=discord.VoiceState, channel=vc1, mute=False, deaf=False)
    vs2 = MagicMock(spec=discord.VoiceState, channel=vc2, mute=False, deaf=False)
    await cog.on_voice_state_update(member, vs_none, vs1)
    assert log_ch.send.call_args.kwargs["embed"].title == "Voice Joined"
    await cog.on_voice_state_update(member, vs1, vs2)
    assert log_ch.send.call_args.kwargs["embed"].title == "Voice Moved"
    await cog.on_voice_state_update(member, vs2, vs_none)
    assert log_ch.send.call_args.kwargs["embed"].title == "Voice Left"

    # 9. Moderation action hook
    await cog.log_moderation_action(guild, case_id=7, action="ban", moderator_id=2, target_id=10, reason="spam")
    assert "MOD" in log_ch.send.call_args.kwargs["embed"].title.upper()
    assert len(LOG_CATEGORIES) == 9

    await db.close()
    await bot.close()


@pytest.mark.asyncio
async def test_logging_error_resilience_and_moderation_hook_safety(tmp_path: Path) -> None:
    db = Database(tmp_path / "logging_errors.db")
    await db.connect()
    await db.initialize()
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    log_cog = Logging(bot)
    mod_cog = Moderation(bot)
    await bot.add_cog(log_cog)
    await bot.add_cog(mod_cog)
    await log_cog.service.set_enabled(1, True)
    await log_cog.service.set_channel(1, "default", 500)

    embed = discord.Embed(title="Test")

    # Deleted / missing channel
    guild_missing = _make_guild(1, log_channel=None)
    assert await log_cog.service.dispatch_log(guild_missing, "role", embed) is False

    # Missing permissions pre-flight
    ch_no_perm = _make_log_channel(500, send_messages=False, embed_links=False)
    guild_no_perm = _make_guild(1, log_channel=ch_no_perm)
    assert await log_cog.service.dispatch_log(guild_no_perm, "role", embed) is False
    ch_no_perm.send.assert_not_awaited()

    # Forbidden / NotFound / HTTPException handled safely
    for exc in (
        discord.Forbidden(MagicMock(status=403, reason="Forbidden"), "Missing Permissions"),
        discord.NotFound(MagicMock(status=404, reason="Not Found"), "Unknown Channel"),
        discord.HTTPException(MagicMock(status=500, reason="Error"), "Server Error"),
    ):
        ch_err = _make_log_channel(500)
        ch_err.send = AsyncMock(side_effect=exc)
        guild_err = _make_guild(1, log_channel=ch_err)
        assert await log_cog.service.dispatch_log(guild_err, "role", embed) is False

    # Moderation _record_case_safe still returns case_id even if logging throws
    log_cog.log_moderation_action = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
    ctx = MagicMock(spec=commands.Context, guild=_make_guild(1), author=_make_member(2))
    case_id = await mod_cog._record_case_safe(ctx, target_id=10, action="warn", reason="test")
    assert case_id == 1

    await db.close()
    await bot.close()


@pytest.mark.asyncio
async def test_logging_extension_load_unload_and_command_permissions(tmp_path: Path) -> None:
    db = Database(tmp_path / "logging_cmds.db")
    await db.connect()
    await db.initialize()
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.is_owner = AsyncMock(return_value=False)  # type: ignore[method-assign]
    bot.db = db  # type: ignore[attr-defined]

    await bot.load_extension("tsukina.cogs.logging")
    group = bot.get_command("logging")
    assert group is not None and isinstance(group, commands.HybridGroup)
    sub_names = {cmd.name for cmd in group.commands}
    assert sub_names == {"enable", "disable", "channel", "toggle", "reset"}
    app_sub_names = {cmd.name for cmd in group.app_command.commands}
    assert app_sub_names == {"status", "enable", "disable", "channel", "toggle", "reset"}

    # Non-admin denied by @require_level(AccessLevel.ADMINISTRATOR)
    non_admin = _make_member(55)
    non_admin.guild_permissions = discord.Permissions.none()
    guild = _make_guild(1)
    ctx_denied = MagicMock(spec=commands.Context, bot=bot, author=non_admin, guild=guild)
    with pytest.raises(InsufficientAccessError):
        for check in group.checks:
            await check(ctx_denied)

    # Admin command flow: enable, channel, toggle, status, disable
    cog = bot.get_cog("Logging")
    assert isinstance(cog, Logging)
    ctx_ok = MagicMock(spec=commands.Context, guild=guild, author=_make_member(999), send=AsyncMock())
    await cog.logging_enable.callback(cog, ctx_ok)
    log_ch = _make_log_channel(500)
    log_ch.guild = guild
    await cog.logging_channel.callback(cog, ctx_ok, "default", log_ch)
    await cog.logging_toggle.callback(cog, ctx_ok, "voice")
    await cog.logging_group.callback(cog, ctx_ok)
    await cog.logging_disable.callback(cog, ctx_ok)
    cfg = await cog.service.get_config(1)
    assert cfg.enabled is False
    assert cfg.default_channel_id == 500
    assert cfg.get_explicit_channel_id("voice") is None

    # Unload cleanly
    await bot.unload_extension("tsukina.cogs.logging")
    assert bot.get_cog("Logging") is None

    await db.close()
    await bot.close()


@pytest.mark.asyncio
async def test_logging_rapid_legitimate_state_changes_and_selective_dedup(tmp_path: Path) -> None:
    db = Database(tmp_path / "logging_dedup_selective.db")
    await db.connect()
    await db.initialize()
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Logging(bot)
    await cog.service.set_enabled(1, True)
    await cog.service.set_channel(1, "default", 500)

    log_ch = _make_log_channel(500)
    guild = _make_guild(1, log_channel=log_ch)
    member = _make_member(10, guild=guild)
    text_ch = MagicMock(spec=discord.TextChannel, id=100, name="general", mention="<#100>", guild=guild, category_id=None, topic="a", slowmode_delay=0)

    # 1. Voice join -> leave -> rejoin -> move -> move back (all within 10s)
    vc1 = MagicMock(spec=discord.VoiceChannel, id=701, mention="<#701>")
    vc2 = MagicMock(spec=discord.VoiceChannel, id=702, mention="<#702>")
    vs_none = MagicMock(spec=discord.VoiceState, channel=None, mute=False, deaf=False)
    vs1 = MagicMock(spec=discord.VoiceState, channel=vc1, mute=False, deaf=False)
    vs2 = MagicMock(spec=discord.VoiceState, channel=vc2, mute=False, deaf=False)
    await cog.on_voice_state_update(member, vs_none, vs1)
    await cog.on_voice_state_update(member, vs1, vs_none)
    await cog.on_voice_state_update(member, vs_none, vs1)
    await cog.on_voice_state_update(member, vs1, vs2)
    await cog.on_voice_state_update(member, vs2, vs1)
    assert log_ch.send.await_count == 5

    # 2. Message edits: A->B (logged), exact duplicate A->B (suppressed), B->A (logged)
    log_ch.send.reset_mock()
    m_a = MagicMock(spec=discord.Message, id=10, guild=guild, author=member, channel=text_ch, webhook_id=None, content="A", jump_url="")
    m_b = MagicMock(spec=discord.Message, id=10, guild=guild, author=member, channel=text_ch, webhook_id=None, content="B", jump_url="")
    await cog.on_message_edit(m_a, m_b)
    await cog.on_message_edit(m_a, m_b)  # exact duplicate transition -> suppressed
    await cog.on_message_edit(m_b, m_a)  # legitimate revert -> logged
    assert log_ch.send.await_count == 2

    # 3. Role toggle Old -> New -> Old logs both updates
    log_ch.send.reset_mock()
    r_old = MagicMock(spec=discord.Role, id=50, name="Old", mention="<@&50>", guild=guild, color=discord.Color.default(), permissions=discord.Permissions.none(), hoist=False, mentionable=False)
    r_new = MagicMock(spec=discord.Role, id=50, name="New", mention="<@&50>", guild=guild, color=discord.Color.default(), permissions=discord.Permissions.none(), hoist=False, mentionable=False)
    await cog.on_guild_role_update(r_old, r_new)
    await cog.on_guild_role_update(r_new, r_old)
    assert log_ch.send.await_count == 2

    # 4. Channel toggle a -> b -> a logs both updates
    log_ch.send.reset_mock()
    ch_b = MagicMock(spec=discord.TextChannel, id=100, name="general-b", mention="<#100>", guild=guild, category_id=None, topic="a", slowmode_delay=0)
    await cog.on_guild_channel_update(text_ch, ch_b)
    await cog.on_guild_channel_update(ch_b, text_ch)
    assert log_ch.send.await_count == 2

    # 5. Member join -> leave -> rejoin logs all 3
    log_ch.send.reset_mock()
    await cog.on_member_join(member)
    await cog.on_member_remove(member)
    await cog.on_member_join(member)
    assert log_ch.send.await_count == 3

    # 6. Genuine unique-event duplicates remain suppressed (delete & moderation case)
    log_ch.send.reset_mock()
    del_msg = MagicMock(spec=discord.Message, id=777, guild=guild, author=member, channel=text_ch, webhook_id=None, content="bye", attachments=[])
    await cog.on_message_delete(del_msg)
    await cog.on_message_delete(del_msg)
    await cog.log_moderation_action(guild, case_id=12, action="warn", moderator_id=2, target_id=10, reason="r")
    await cog.log_moderation_action(guild, case_id=12, action="warn", moderator_id=2, target_id=10, reason="r")
    assert log_ch.send.await_count == 2

    await db.close()
    await bot.close()


@pytest.mark.asyncio
async def test_logging_reset_confirmation_flows_and_edit_failures(tmp_path: Path) -> None:
    from tsukina.ui.views import ConfirmActionView

    db = Database(tmp_path / "logging_reset_flows.db")
    await db.connect()
    await db.initialize()
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Logging(bot)
    guild = _make_guild(1)
    admin = _make_member(10)

    async def _run_reset(decision: bool | None, edit_exc: Exception | None = None):
        msg = MagicMock(spec=discord.Message)
        msg.edit = AsyncMock(side_effect=edit_exc) if edit_exc else AsyncMock()
        ctx = MagicMock(spec=commands.Context, guild=guild, author=admin)
        captured_view = None

        async def fake_send(*args, **kwargs):
            nonlocal captured_view
            captured_view = kwargs["view"]
            captured_view.confirmed = decision
            captured_view.stop()
            return msg

        ctx.send = AsyncMock(side_effect=fake_send)
        await cog.logging_reset.callback(cog, ctx)
        return msg, captured_view

    # 1. Cancel leaves config intact
    await cog.service.set_enabled(1, True)
    msg, _ = await _run_reset(False)
    assert (await cog.service.get_config(1)).enabled is True
    assert msg.edit.call_args.kwargs["embed"].title == "Cancelled"

    # 2. Timeout (confirmed=None) leaves config intact
    msg, _ = await _run_reset(None)
    assert (await cog.service.get_config(1)).enabled is True
    assert msg.edit.call_args.kwargs["embed"].title == "Cancelled"

    # 3. Successful confirm resets config and edits message
    msg, _ = await _run_reset(True)
    assert (await cog.service.get_config(1)).enabled is False
    assert msg.edit.call_args.kwargs["embed"].title == "Logging Reset"

    # 4. Deleted message (NotFound) during edit still resets config cleanly
    await cog.service.set_enabled(1, True)
    not_found = discord.NotFound(MagicMock(status=404, reason="Not Found"), "Unknown Message")
    await _run_reset(True, edit_exc=not_found)
    assert (await cog.service.get_config(1)).enabled is False

    # 5. HTTPException during edit still resets config cleanly
    await cog.service.set_enabled(1, True)
    http_err = discord.HTTPException(MagicMock(status=500, reason="Error"), "Server Error")
    await _run_reset(True, edit_exc=http_err)
    assert (await cog.service.get_config(1)).enabled is False

    # 6. Unauthorized user interaction rejected ephemerally
    view = ConfirmActionView(author_id=admin.id)
    other_interaction = MagicMock(spec=discord.Interaction)
    other_interaction.user = _make_member(9999)
    other_interaction.response.send_message = AsyncMock()
    allowed = await view.interaction_check(other_interaction)
    assert allowed is False
    other_interaction.response.send_message.assert_awaited_once()
    assert other_interaction.response.send_message.call_args.kwargs["ephemeral"] is True

    await db.close()
    await bot.close()
