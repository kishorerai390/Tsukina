"""Comprehensive tests for Punishment Configuration & Automatic Enforcement."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from tsukina.database import Database
from tsukina.services.punishment_service import PunishmentService


def _make_member(uid: int, *, role_pos: int = 1, perms: discord.Permissions | None = None) -> MagicMock:
    m = MagicMock(spec=discord.Member)
    m.id = uid
    m.guild_permissions = perms or discord.Permissions.none()
    m.top_role = MagicMock(spec=discord.Role)
    m.top_role.position = role_pos
    m.top_role.__le__ = lambda self, other: role_pos <= other.position
    m.top_role.__gt__ = lambda self, other: role_pos > other.position
    m.send = AsyncMock()
    m.timeout = AsyncMock()
    m.kick = AsyncMock()
    m.ban = AsyncMock()
    return m


def _make_guild(gid: int = 1, *, bot_perms: discord.Permissions | None = None, bot_role_pos: int = 10) -> MagicMock:
    guild = MagicMock(spec=discord.Guild)
    guild.id = gid
    guild.name = f"Guild-{gid}"
    guild.owner_id = 999
    guild.me = _make_member(
        1,
        role_pos=bot_role_pos,
        perms=discord.Permissions.all() if bot_perms is None else bot_perms,
    )
    guild.unban = AsyncMock()
    return guild


@pytest.mark.asyncio
async def test_config_crud_persistence_and_guild_isolation(tmp_path: Path) -> None:
    db_path = tmp_path / "punishments.db"
    db = Database(db_path)
    await db.connect()
    await db.initialize()
    svc = PunishmentService(db)

    await svc.set_config(guild_id=1, violation_type="spam", punishment_type="timeout", duration_seconds=300, updated_by=10)
    await svc.set_config(guild_id=2, violation_type="spam", punishment_type="ban", updated_by=20)

    c1 = await svc.get_config(1, "spam")
    c2 = await svc.get_config(2, "spam")
    assert c1 is not None and c1.punishment_type == "timeout" and c1.duration_seconds == 300
    assert c2 is not None and c2.punishment_type == "ban" and c2.duration_seconds is None

    # Persistence across new service/db instance
    await db.close()
    db2 = Database(db_path)
    await db2.connect()
    svc2 = PunishmentService(db2)
    assert len(await svc2.list_configs(1)) == 1
    assert await svc2.reset_config(1, "spam", actor_id=10) is True
    assert await svc2.get_config(1, "spam") is None
    assert await svc2.get_config(2, "spam") is not None
    await db2.close()


@pytest.mark.asyncio
async def test_invalid_configurations_rejected(tmp_path: Path) -> None:
    db = Database(tmp_path / "invalid.db")
    await db.connect()
    await db.initialize()
    svc = PunishmentService(db)

    with pytest.raises(ValueError):
        await svc.set_config(guild_id=1, violation_type="unknown", punishment_type="warn", updated_by=10)
    with pytest.raises(ValueError):
        await svc.set_config(guild_id=1, violation_type="spam", punishment_type="nuke", updated_by=10)
    with pytest.raises(ValueError):
        await svc.set_config(guild_id=1, violation_type="spam", punishment_type="timeout", duration_seconds=0, updated_by=10)
    await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("punishment,duration", [
    ("warn", None),
    ("timeout", 600),
    ("kick", None),
    ("ban", None),
    ("softban", None),
])
async def test_enforce_all_five_punishments(tmp_path: Path, punishment: str, duration: int | None) -> None:
    db = Database(tmp_path / f"{punishment}.db")
    await db.connect()
    await db.initialize()
    svc = PunishmentService(db)
    await svc.set_config(
        guild_id=1,
        violation_type="spam",
        punishment_type=punishment,
        duration_seconds=duration,
        updated_by=10,
    )

    guild = _make_guild(1)
    target = _make_member(50, role_pos=2)

    res = await svc.enforce_punishment(guild, target, "spam", "Automated spam", event_id=f"evt-{punishment}")
    assert res.executed is True
    assert res.punishment_type == punishment
    assert res.case_id == 1
    assert res.dm_sent is True

    if punishment == "timeout":
        target.timeout.assert_awaited_once()
    elif punishment == "kick":
        target.kick.assert_awaited_once()
    elif punishment == "ban":
        target.ban.assert_awaited_once()
    elif punishment == "softban":
        target.ban.assert_awaited_once()
        guild.unban.assert_awaited_once()

    await db.close()


@pytest.mark.asyncio
async def test_missing_config_duplicate_event_perms_hierarchy_and_api_failure(tmp_path: Path) -> None:
    db = Database(tmp_path / "guards.db")
    await db.connect()
    await db.initialize()
    svc = PunishmentService(db)

    guild = _make_guild(1)
    target = _make_member(50, role_pos=2)

    # Missing config -> no execution
    res_missing = await svc.enforce_punishment(guild, target, "links", "bad link")
    assert res_missing.executed is False

    await svc.set_config(guild_id=1, violation_type="links", punishment_type="ban", updated_by=10)

    # Duplicate event prevention
    res1 = await svc.enforce_punishment(guild, target, "links", "bad link", event_id="msg-1")
    res2 = await svc.enforce_punishment(guild, target, "links", "bad link", event_id="msg-1")
    assert res1.executed is True
    assert res2.executed is False

    # Missing bot permissions
    no_perm_guild = _make_guild(1, bot_perms=discord.Permissions.none())
    res_perm = await svc.enforce_punishment(no_perm_guild, target, "links", "bad link", event_id="msg-2")
    assert res_perm.executed is False

    # Role hierarchy failure
    high_target = _make_member(51, role_pos=20)
    res_hier = await svc.enforce_punishment(guild, high_target, "links", "bad link", event_id="msg-3")
    assert res_hier.executed is False

    # Discord API failure -> no false case created
    resp = MagicMock(status=500, reason="Server Error")
    target.ban = AsyncMock(side_effect=discord.HTTPException(resp, "API fail"))
    # DM failure should not block execution attempt
    target.send = AsyncMock(side_effect=discord.HTTPException(resp, "DM closed"))
    res_api = await svc.enforce_punishment(guild, target, "links", "bad link", event_id="msg-4")
    assert res_api.executed is False
    assert res_api.case_id is None

    await db.close()


@pytest.mark.asyncio
async def test_violation_registry_validation_and_extension() -> None:
    from tsukina.services.punishment_service import ViolationDefinition, ViolationRegistry

    reg = ViolationRegistry()
    reg.register(ViolationDefinition(id="spam", display_name="Spam", allowed_punishments=("warn", "timeout")))
    assert reg.get("spam").display_name == "Spam"

    with pytest.raises(ValueError):
        reg.register(ViolationDefinition(id="spam", display_name="Dup"))
    with pytest.raises(ValueError):
        reg.register(ViolationDefinition(id="1invalid", display_name="Bad"))
    with pytest.raises(ValueError):
        reg.register(ViolationDefinition(id="ok_id", display_name="BadP", allowed_punishments=("nuke",)))
    with pytest.raises(ValueError):
        reg.get("missing")


@pytest.mark.asyncio
async def test_persistent_event_deduplication_concurrency_and_recovery(tmp_path: Path) -> None:
    import asyncio
    from tsukina.services.punishment_service import build_message_event_id

    db_path = tmp_path / "dedup.db"
    db = Database(db_path)
    await db.connect()
    await db.initialize()
    svc = PunishmentService(db)

    await svc.set_config(guild_id=1, violation_type="spam", punishment_type="warn", updated_by=10)
    guild = _make_guild(1)
    target = _make_member(50, role_pos=2)

    eid = build_message_event_id(1, 200, 300, "spam")

    # Concurrent duplicate requests -> only 1 executes
    r1, r2, r3 = await asyncio.gather(
        svc.enforce_punishment(guild, target, "spam", "spam", event_id=eid),
        svc.enforce_punishment(guild, target, "spam", "spam", event_id=eid),
        svc.enforce_punishment(guild, target, "spam", "spam", event_id=eid),
    )
    executed_count = sum(1 for r in (r1, r2, r3) if r.executed)
    assert executed_count == 1

    # Persists after DB reopen
    await db.close()
    db2 = Database(db_path)
    await db2.connect()
    svc2 = PunishmentService(db2)
    r_after = await svc2.enforce_punishment(guild, target, "spam", "spam", event_id=eid)
    assert r_after.executed is False

    # Abandoned PENDING lease recovery
    eid2 = build_message_event_id(1, 200, 301, "spam")
    await db2.execute(
        "INSERT INTO enforcement_events (guild_id, event_id, violation_type, status, lease_expires_at) "
        "VALUES (1, ?, 'spam', 'PENDING', datetime('now', '-5 minutes'))",
        (eid2,),
    )
    r_rec = await svc2.enforce_punishment(guild, target, "spam", "spam", event_id=eid2)
    assert r_rec.executed is True

    # TTL cleanup
    await db2.execute("UPDATE enforcement_events SET updated_at = datetime('now', '-48 hours')")
    cleaned = await svc2.cleanup_expired_events(retention_hours=24)
    assert cleaned >= 2

    await db2.close()


@pytest.mark.asyncio
async def test_timeout_error_marks_unknown_and_dm_not_sent_on_failure(tmp_path: Path) -> None:
    import asyncio
    from tsukina.services.punishment_service import build_event_id

    db = Database(tmp_path / "unknown.db")
    await db.connect()
    await db.initialize()
    svc = PunishmentService(db)
    await svc.set_config(guild_id=1, violation_type="spam", punishment_type="ban", updated_by=10)

    guild = _make_guild(1)
    target = _make_member(50, role_pos=2)
    target.ban = AsyncMock(side_effect=asyncio.TimeoutError())

    eid = build_event_id(1, 50, "spam", "src-1")
    res = await svc.enforce_punishment(guild, target, "spam", "spam", event_id=eid)
    assert res.executed is False
    assert "UNKNOWN" in (res.error or "")
    target.send.assert_not_awaited()

    row = await db.fetchone("SELECT status FROM enforcement_events WHERE guild_id = 1 AND event_id = ?", (eid,))
    assert row is not None and row["status"] == "UNKNOWN"

    # UNKNOWN events are not automatically retried
    res_retry = await svc.enforce_punishment(guild, target, "spam", "spam", event_id=eid)
    assert res_retry.executed is False
    assert "Duplicate or in-flight" in (res_retry.error or "")

    await db.close()


@pytest.mark.asyncio
async def test_trigger_count_boundaries_isolation_and_window_reset(tmp_path: Path) -> None:
    from datetime import timedelta
    from tsukina.services.punishment_service import build_event_id

    db = Database(tmp_path / "trigger.db")
    await db.connect()
    await db.initialize()
    svc = PunishmentService(db)

    await svc.set_config(
        guild_id=1,
        violation_type="spam",
        punishment_type="timeout",
        duration_seconds=600,
        trigger_count=3,
        updated_by=10,
    )

    guild = _make_guild(1)
    target1 = _make_member(50, role_pos=2)
    target2 = _make_member(51, role_pos=2)

    # 1st and 2nd violations for target1 do not execute timeout
    r1 = await svc.enforce_punishment(guild, target1, "spam", "s1", event_id=build_event_id(1, 50, "spam", "1"))
    r2 = await svc.enforce_punishment(guild, target1, "spam", "s2", event_id=build_event_id(1, 50, "spam", "2"))
    assert r1.executed is False
    assert r2.executed is False
    target1.timeout.assert_not_awaited()

    # Duplicate event_id does not increment counter
    r2_dup = await svc.enforce_punishment(guild, target1, "spam", "s2", event_id=build_event_id(1, 50, "spam", "2"))
    assert r2_dup.executed is False

    # User isolation: target2's 1st violation does not trigger target1's 3rd
    r_other = await svc.enforce_punishment(guild, target2, "spam", "s1", event_id=build_event_id(1, 51, "spam", "1"))
    assert r_other.executed is False

    # 3rd violation for target1 triggers timeout with exact 600s duration and resets counter
    r3 = await svc.enforce_punishment(guild, target1, "spam", "s3", event_id=build_event_id(1, 50, "spam", "3"))
    assert r3.executed is True
    target1.timeout.assert_awaited_once()
    assert target1.timeout.call_args.args[0] == timedelta(seconds=600)

    # Counter was reset, so next violation is 1/3 again
    r4 = await svc.enforce_punishment(guild, target1, "spam", "s4", event_id=build_event_id(1, 50, "spam", "4"))
    assert r4.executed is False

    # Expired window resets counter to 1
    await db.execute(
        "UPDATE violation_counters SET window_started_at = datetime('now', '-48 hours') WHERE guild_id = 1 AND user_id = 50"
    )
    r5 = await svc.enforce_punishment(guild, target1, "spam", "s5", event_id=build_event_id(1, 50, "spam", "5"))
    assert r5.executed is False

    await db.close()


@pytest.mark.asyncio
async def test_punishment_view_all_individual_and_invalid(tmp_path: Path) -> None:
    from discord.ext import commands
    from tsukina.cogs.moderation.cog import Moderation

    db = Database(tmp_path / "view.db")
    await db.connect()
    await db.initialize()

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Moderation(bot)

    await cog.punishments.set_config(
        guild_id=1,
        violation_type="spam",
        punishment_type="timeout",
        duration_seconds=600,
        trigger_count=5,
        updated_by=10,
    )

    ctx = MagicMock(spec=commands.Context)
    ctx.guild = _make_guild(1)
    ctx.send = AsyncMock()

    # View all
    await cog.punishment_view.callback(cog, ctx, "all")
    embed_all = ctx.send.call_args.kwargs["embed"]
    assert len(embed_all.fields) == len(cog.punishments.registry.all())

    # View individual
    await cog.punishment_view.callback(cog, ctx, "spam")
    embed_one = ctx.send.call_args.kwargs["embed"]
    assert "timeout" in (embed_one.description or "")
    assert "5" in (embed_one.description or "")

    # View invalid (graceful error embed, no exception)
    await cog.punishment_view.callback(cog, ctx, "nonexistent")
    embed_err = ctx.send.call_args.kwargs["embed"]
    assert embed_err.title == "Invalid Violation"

    await db.close()
    await bot.close()
