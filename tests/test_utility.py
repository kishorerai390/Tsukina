"""Tests for Phase 13.1 Personal Reminders, ServerInfo, and UserInfo."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from tsukina.cogs.utility.cog import Utility, build_serverinfo_embed, build_userinfo_embed
from tsukina.database import Database
from tsukina.services.reminder_service import ReminderService, parse_duration


def test_parse_duration_valid_and_invalid() -> None:
    assert parse_duration("10m") == 600
    assert parse_duration("2h") == 7200
    assert parse_duration("1d") == 86400
    assert parse_duration("1w") == 604800
    assert parse_duration("1h30m") == 5400

    for bad in ("", "abc", "5s", "400d"):
        with pytest.raises(ValueError):
            parse_duration(bad)


@pytest.mark.asyncio
async def test_reminder_lifecycle_isolation_retries_and_recovery(tmp_path: Path) -> None:
    db = Database(tmp_path / "reminders.db")
    await db.connect()
    await db.initialize()

    clock = [1000.0]
    svc = ReminderService(db, now_fn=lambda: clock[0], max_pending_per_user=2, max_attempts=2, lease_seconds=60.0)

    r1 = await svc.create_reminder(1, 100, 60, "Check build")
    r2 = await svc.create_reminder(2, 100, 120, "Other guild reminder")
    assert r1.status == "PENDING"
    assert r2.guild_id == 2

    # Per-user pending limit enforced
    with pytest.raises(ValueError):
        await svc.create_reminder(1, 100, 60, "Third reminder")

    # User ownership isolation on list and cancel
    assert len(await svc.list_user_reminders(200)) == 0
    assert await svc.cancel_reminder(200, r1.id) is False
    assert await svc.cancel_reminder(100, r2.id) is True

    # Not due yet
    assert await svc.claim_due_reminders() == []

    # Due at t=1060
    clock[0] = 1060.0
    claimed = await svc.claim_due_reminders()
    assert [c.id for c in claimed] == [r1.id]

    # Duplicate claim prevented while PROCESSING
    assert await svc.claim_due_reminders() == []

    # Failed DM -> retryable PENDING with backoff
    status = await svc.mark_retry_or_failed(r1.id, "DMs closed")
    assert status == "PENDING"

    # Not eligible before backoff (30s)
    clock[0] = 1070.0
    assert await svc.claim_due_reminders() == []

    # Eligible after backoff -> second failure marks FAILED
    clock[0] = 1095.0
    claimed2 = await svc.claim_due_reminders()
    assert [c.id for c in claimed2] == [r1.id]
    assert await svc.mark_retry_or_failed(r1.id, "Still closed") == "FAILED"

    # Lease recovery after restart for a new reminder
    r3 = await svc.create_reminder(1, 100, 10, "Lease test")
    clock[0] = 1105.0
    assert [c.id for c in await svc.claim_due_reminders()] == [r3.id]
    clock[0] = 1170.0  # > 60s lease expired
    recovered = await svc.claim_due_reminders()
    assert [c.id for c in recovered] == [r3.id]
    await svc.mark_delivered(r3.id)
    assert await svc.claim_due_reminders() == []

    await db.close()


@pytest.mark.asyncio
async def test_utility_cog_delivery_and_info_embeds(tmp_path: Path) -> None:
    db = Database(tmp_path / "util_cog.db")
    await db.connect()
    await db.initialize()

    intents = discord.Intents.default()
    bot = commands.Bot(command_prefix="!", intents=intents)
    bot.db = db
    await bot.load_extension("tsukina.cogs.utility")
    cog = bot.get_cog("Utility")
    assert isinstance(cog, Utility)
    await cog.cog_unload()

    clock = [2000.0]
    cog.service = ReminderService(db, now_fn=lambda: clock[0])
    rem = await cog.service.create_reminder(1, 42, 30, "Hydrate!")

    user = MagicMock(spec=discord.User)
    user.send = AsyncMock()
    bot.get_user = MagicMock(return_value=user)

    clock[0] = 2030.0
    await cog.run_reminder_cycle()
    user.send.assert_awaited_once()
    assert await cog.service.list_user_reminders(42) == []

    # ServerInfo & UserInfo embeds
    guild = MagicMock(spec=discord.Guild)
    guild.name = "Tsukina Dev"
    guild.id = 12345
    guild.owner_id = 42
    guild.created_at = datetime(2024, 1, 1, tzinfo=timezone.utc)
    guild.member_count = 10
    guild.text_channels = [MagicMock(), MagicMock()]
    guild.voice_channels = [MagicMock()]
    guild.roles = [MagicMock(), MagicMock()]
    guild.premium_tier = 1
    guild.premium_subscription_count = 2
    guild.verification_level = "medium"
    guild.icon = None
    s_embed = build_serverinfo_embed(guild)
    assert "Tsukina Dev" in (s_embed.title or "")

    member = MagicMock(spec=discord.Member)
    member.display_name = "Tester"
    member.name = "tester"
    member.id = 42
    member.bot = False
    member.nick = "TestNick"
    member.created_at = datetime(2023, 1, 1, tzinfo=timezone.utc)
    member.joined_at = datetime(2024, 2, 1, tzinfo=timezone.utc)
    role = MagicMock(spec=discord.Role, mention="<@&99>")
    role.is_default.return_value = False
    member.roles = [role]
    member.display_avatar = None
    u_embed = build_userinfo_embed(member, level=3, xp=420)
    assert "Tester" in (u_embed.title or "")
    assert any(f.name == "Leveling" and "Level `3`" in (f.value or "") for f in u_embed.fields)

    await bot.close()
    await db.close()


@pytest.mark.asyncio
async def test_concurrent_claims_and_discord_exception_isolation(tmp_path: Path) -> None:
    import asyncio

    db = Database(tmp_path / "util_conc.db")
    await db.connect()
    await db.initialize()

    clock = [3000.0]
    svc = ReminderService(db, now_fn=lambda: clock[0])
    r1 = await svc.create_reminder(1, 10, 10, "Fail Forbidden")
    r2 = await svc.create_reminder(1, 20, 10, "Succeed")

    clock[0] = 3010.0
    c1, c2 = await asyncio.gather(svc.claim_due_reminders(), svc.claim_due_reminders())
    assert len(c1) + len(c2) == 2

    # Test Discord Forbidden isolation in run_reminder_cycle
    r3 = await svc.create_reminder(1, 30, 10, "Will fail")
    r4 = await svc.create_reminder(1, 40, 10, "Will succeed")
    clock[0] = 3020.0

    intents = discord.Intents.default()
    bot = commands.Bot(command_prefix="!", intents=intents)
    bot.db = db
    cog = Utility(bot)
    cog.service = svc

    u_fail = MagicMock(spec=discord.User)
    u_fail.send = AsyncMock(side_effect=discord.Forbidden(MagicMock(), "DMs closed"))
    u_ok = MagicMock(spec=discord.User)
    u_ok.send = AsyncMock()
    bot.get_user = MagicMock(side_effect=lambda uid: u_fail if uid == 30 else u_ok)

    await cog.run_reminder_cycle()
    u_fail.send.assert_awaited_once()
    u_ok.send.assert_awaited_once()
    assert await svc.list_user_reminders(40) == []
    assert len(await svc.list_user_reminders(30)) == 1  # retryable PENDING

    await bot.close()
    await db.close()
