"""Tests for Phase 10.11 Transcript Retrieval & Phase 10.12 Ticket SLA."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from tsukina.cogs.tickets.cog import Tickets
from tsukina.database import Database
from tsukina.services.sla_service import SLAService
from tsukina.services.ticket_service import TicketService


@pytest.mark.asyncio
async def test_transcript_retrieval_and_archive_commands(tmp_path: Path) -> None:
    db = Database(tmp_path / "t_arch.db")
    await db.connect()
    await db.initialize()

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Tickets(bot)

    r = await cog.service.reserve_ticket(1, creator_id=50)
    await cog.service.finalize_ticket(1, r.ticket_number, channel_id=9001)
    await cog.service.record_transcript(1, 1, 3, 50, transcript_html="<html>v1</html>")
    await cog.service.record_transcript(1, 1, 5, 50, transcript_html="<html>v2</html>")
    await cog.service.delete_ticket(1, 1)  # Deleted ticket still retains transcripts

    guild = MagicMock(spec=discord.Guild, id=1, name="Tsukina")
    staff = MagicMock(spec=discord.Member, id=99, roles=[])
    staff.guild_permissions = discord.Permissions(manage_channels=True)
    non_staff = MagicMock(spec=discord.Member, id=50, roles=[])
    non_staff.guild_permissions = discord.Permissions.none()

    ctx = MagicMock(spec=commands.Context, guild=guild, author=non_staff)
    ctx.send = AsyncMock()
    await cog.ticket_transcript.callback(cog, ctx, 1)
    assert ctx.send.call_args.kwargs["embed"].title == "Staff Only"

    ctx.author = staff
    await cog.ticket_transcript.callback(cog, ctx, 1)
    assert ctx.send.call_args.kwargs["file"].filename == "ticket-0001.html"

    await cog.ticket_transcripts.callback(cog, ctx, 1, None)
    assert "Total versions: **2**" in (ctx.send.call_args.kwargs["embed"].description or "")

    await cog.ticket_transcripts.callback(cog, ctx, 1, 1)
    assert ctx.send.call_args.kwargs["file"].filename == "ticket-0001-v1.html"

    await db.close()
    await bot.close()


@pytest.mark.asyncio
async def test_sla_config_response_tracking_pause_and_escalation(tmp_path: Path) -> None:
    db = Database(tmp_path / "t_sla.db")
    await db.connect()
    await db.initialize()

    tsvc = TicketService(db)
    sla = SLAService(db)

    with pytest.raises(ValueError):
        await sla.update_config(1, first_response_minutes=0)
    with pytest.raises(ValueError):
        await sla.update_config(1, warning_percent=100)

    cfg = await sla.update_config(1, enabled=True, first_response_minutes=10, warning_percent=50)
    assert cfg.enabled is True and cfg.first_response_minutes == 10

    # Ticket 1: overdue for escalation
    r1 = await tsvc.reserve_ticket(1, creator_id=50)
    await tsvc.finalize_ticket(1, r1.ticket_number, channel_id=8001)
    await db.execute(
        "UPDATE tickets SET created_at = datetime('now', '-15 minutes') WHERE guild_id = 1 AND ticket_number = 1"
    )

    # Ticket 2: due for warning
    r2 = await tsvc.reserve_ticket(1, creator_id=51)
    await tsvc.finalize_ticket(1, r2.ticket_number, channel_id=8002)
    await db.execute(
        "UPDATE tickets SET created_at = datetime('now', '-6 minutes') WHERE guild_id = 1 AND ticket_number = 2"
    )

    warn_list, esc_list = await sla.claim_due_escalations(1)
    assert esc_list == [1]
    assert warn_list == [2]

    await sla.mark_notification_delivered(1, 1, "escalate")
    await sla.mark_notification_delivered(1, 2, "warn")

    # Second run does not duplicate
    warn2, esc2 = await sla.claim_due_escalations(1)
    assert warn2 == [] and esc2 == []

    # First staff response is idempotent
    assert await sla.record_staff_response(1, 2) is True
    assert await sla.record_staff_response(1, 2) is False

    # Pause & resume
    await sla.pause_sla(1, 2)
    await sla.resume_sla(1, 2)

    rep = await sla.get_sla_report(1)
    assert rep["total"] == 2 and rep["breached"] == 1

    await db.close()


@pytest.mark.asyncio
async def test_sla_scheduler_cycle_delivery_and_lifecycle_pause(tmp_path: Path) -> None:
    from tsukina.ui.ticket_views import close_and_hide_ticket, reopen_and_show_ticket

    db = Database(tmp_path / "t_sched.db")
    await db.connect()
    await db.initialize()

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Tickets(bot)

    await cog.sla.update_config(1, enabled=True, first_response_minutes=10, warning_percent=50, escalation_channel_id=777)

    r1 = await cog.service.reserve_ticket(1, creator_id=50)
    t1 = await cog.service.finalize_ticket(1, r1.ticket_number, channel_id=8001)
    await db.execute("UPDATE tickets SET created_at = datetime('now', '-15 minutes') WHERE guild_id = 1 AND ticket_number = 1")

    esc_chan = MagicMock(spec=discord.TextChannel, id=777)
    esc_chan.send = AsyncMock()
    guild = MagicMock(spec=discord.Guild, id=1, name="Tsukina")
    guild.get_channel = lambda cid: esc_chan if cid == 777 else None
    guild.get_member = lambda uid: None
    esc_chan.guild = guild
    bot.get_guild = lambda gid: guild if gid == 1 else None  # type: ignore[method-assign]

    await cog.run_sla_cycle()
    esc_chan.send.assert_awaited_once()
    assert "SLA Escalation" in esc_chan.send.call_args.kwargs["embed"].title

    # Close pauses SLA, reopen resumes SLA
    async def _empty_hist(**kwargs):
        if False:
            yield None

    tchan = MagicMock(spec=discord.TextChannel, id=8001)
    tchan.set_permissions = AsyncMock()
    tchan.history = _empty_hist
    actor = MagicMock(spec=discord.Member, id=99, mention="<@99>")

    closed = await close_and_hide_ticket(guild, tchan, t1, cog.service, actor, reason="done")
    row_paused = await db.fetchone("SELECT paused_at FROM ticket_sla_tracking WHERE guild_id = 1 AND ticket_number = 1")
    assert row_paused is not None and row_paused["paused_at"] is not None

    await reopen_and_show_ticket(guild, tchan, closed, cog.service, actor)
    row_resumed = await db.fetchone("SELECT paused_at FROM ticket_sla_tracking WHERE guild_id = 1 AND ticket_number = 1")
    assert row_resumed is not None and row_resumed["paused_at"] is None

    await db.close()
    await bot.close()


@pytest.mark.asyncio
async def test_sla_notification_retry_backoff_lease_and_concurrency(tmp_path: Path) -> None:
    import asyncio

    db = Database(tmp_path / "t_notif.db")
    await db.connect()
    await db.initialize()

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Tickets(bot)

    await cog.sla.update_config(1, enabled=True, first_response_minutes=10, warning_percent=50, escalation_channel_id=777)
    r1 = await cog.service.reserve_ticket(1, creator_id=50)
    await cog.service.finalize_ticket(1, r1.ticket_number, channel_id=8001)
    await db.execute("UPDATE tickets SET created_at = datetime('now', '-15 minutes') WHERE guild_id = 1 AND ticket_number = 1")

    # 1. Concurrent claiming -> only 1 worker claims
    c1, c2 = await asyncio.gather(
        cog.sla.claim_due_escalations(1),
        cog.sla.claim_due_escalations(1),
    )
    assert (len(c1[1]) + len(c2[1])) == 1

    # 2. Abandoned PROCESSING lease recovery
    await db.execute(
        "UPDATE ticket_sla_notifications SET lease_expires_at = datetime('now', '-1 minute') "
        "WHERE guild_id = 1 AND ticket_number = 1"
    )
    _, esc_reclaimed = await cog.sla.claim_due_escalations(1)
    assert esc_reclaimed == [1]

    # 3. HTTPException -> RETRYABLE_FAILURE, then retry succeeds -> DELIVERED
    resp = MagicMock(status=500, reason="Error")
    esc_chan = MagicMock(spec=discord.TextChannel, id=777)
    esc_chan.send = AsyncMock(side_effect=discord.HTTPException(resp, "temp fail"))
    guild = MagicMock(spec=discord.Guild, id=1, name="Tsukina")
    guild.get_channel = lambda cid: esc_chan if cid == 777 else None
    esc_chan.guild = guild
    bot.get_guild = lambda gid: guild if gid == 1 else None  # type: ignore[method-assign]

    # Expire lease so run_sla_cycle claims it and hits HTTPException
    await db.execute("UPDATE ticket_sla_notifications SET lease_expires_at = datetime('now', '-1 minute')")
    await cog.run_sla_cycle()
    row_fail = await db.fetchone("SELECT status, attempts FROM ticket_sla_notifications WHERE guild_id = 1 AND ticket_number = 1")
    assert row_fail is not None and row_fail["status"] == "RETRYABLE_FAILURE" and row_fail["attempts"] == 1

    # Fast-forward next_retry_at and succeed
    await db.execute("UPDATE ticket_sla_notifications SET next_retry_at = datetime('now', '-1 minute')")
    esc_chan.send = AsyncMock()
    await cog.run_sla_cycle()
    row_ok = await db.fetchone("SELECT status FROM ticket_sla_notifications WHERE guild_id = 1 AND ticket_number = 1")
    assert row_ok is not None and row_ok["status"] == "DELIVERED"

    # 4. Max retry limit -> PERMANENT_FAILURE
    for _ in range(5):
        st = await cog.sla.mark_notification_failed(1, 1, "escalate", "err", max_attempts=5)
    assert st == "PERMANENT_FAILURE"

    await db.close()
    await bot.close()


@pytest.mark.asyncio
async def test_multi_guild_sla_isolation(tmp_path: Path) -> None:
    db = Database(tmp_path / "t_multi.db")
    await db.connect()
    await db.initialize()

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Tickets(bot)

    await cog.sla.update_config(1, enabled=True, first_response_minutes=10, escalation_channel_id=None)
    await cog.sla.update_config(2, enabled=True, first_response_minutes=10, escalation_channel_id=888)

    r2 = await cog.service.reserve_ticket(2, creator_id=50)
    await cog.service.finalize_ticket(2, r2.ticket_number, channel_id=9002)
    await db.execute("UPDATE tickets SET created_at = datetime('now', '-15 minutes') WHERE guild_id = 2 AND ticket_number = 1")

    esc_chan2 = MagicMock(spec=discord.TextChannel, id=888)
    esc_chan2.send = AsyncMock()
    g2 = MagicMock(spec=discord.Guild, id=2, name="G2")
    g2.get_channel = lambda cid: esc_chan2 if cid == 888 else None
    esc_chan2.guild = g2

    # Guild 1 raises unexpected error; Guild 2 still delivers
    def _get_guild(gid: int):
        if gid == 1:
            raise RuntimeError("unexpected guild 1 error")
        return g2 if gid == 2 else None

    bot.get_guild = _get_guild  # type: ignore[method-assign]
    await cog.run_sla_cycle()
    esc_chan2.send.assert_awaited_once()

    await db.close()
    await bot.close()
