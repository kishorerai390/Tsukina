"""Comprehensive tests for Phase 10.1 Ticket Database & Service."""

from __future__ import annotations

import asyncio
from pathlib import Path

import discord
import pytest

from tsukina.database import Database
from tsukina.services.ticket_service import (
    TicketError,
    TicketService,
    TranscriptMessage,
    build_html_transcript,
)


@pytest.mark.asyncio
async def test_ticket_config_and_category_crud(tmp_path: Path) -> None:
    db = Database(tmp_path / "t_cfg.db")
    await db.connect()
    await db.initialize()
    svc = TicketService(db)

    cfg = await svc.update_config(1, max_open_per_user=2, cooldown_seconds=30, rating_enabled=False)
    assert cfg.max_open_per_user == 2
    assert cfg.cooldown_seconds == 30
    assert cfg.rating_enabled is False
    assert (await svc.get_config(2)).max_open_per_user == 1

    with pytest.raises(TicketError):
        await svc.update_config(1, max_open_per_user=0)

    cat = await svc.create_category(1, "Support", "General help", "🛠️")
    assert cat.name == "Support"
    with pytest.raises(TicketError):
        await svc.create_category(1, "Support")
    assert len(await svc.list_categories(1)) == 1
    assert await svc.delete_category(1, "Support") is True
    assert len(await svc.list_categories(1)) == 0

    await db.close()


@pytest.mark.asyncio
async def test_atomic_reservation_concurrency_and_limits(tmp_path: Path) -> None:
    db = Database(tmp_path / "t_conc.db")
    await db.connect()
    await db.initialize()
    svc = TicketService(db)

    # Default max_open_per_user=1: concurrent reservations for same user -> only 1 succeeds
    results = await asyncio.gather(
        svc.reserve_ticket(1, creator_id=50, category_name="Support"),
        svc.reserve_ticket(1, creator_id=50, category_name="Support"),
        return_exceptions=True,
    )
    successes = [r for r in results if not isinstance(r, Exception)]
    errors = [r for r in results if isinstance(r, TicketError)]
    assert len(successes) == 1
    assert len(errors) == 1

    # Releasing reservation frees the slot
    t1 = successes[0]
    assert await svc.release_reservation(1, t1.ticket_number) is True
    t2 = await svc.reserve_ticket(1, creator_id=50, category_name="Billing")
    opened = await svc.finalize_ticket(1, t2.ticket_number, channel_id=9001)
    assert opened.status == "OPEN" and opened.channel_id == 9001

    # Guild isolation: guild 2 starts at ticket_number=1
    g2 = await svc.reserve_ticket(2, creator_id=50)
    assert g2.ticket_number == 1

    await db.close()


@pytest.mark.asyncio
async def test_ticket_state_transitions_and_feedback(tmp_path: Path) -> None:
    db = Database(tmp_path / "t_state.db")
    await db.connect()
    await db.initialize()
    svc = TicketService(db)

    t = await svc.reserve_ticket(1, creator_id=50)
    await svc.finalize_ticket(1, t.ticket_number, channel_id=8001)

    claimed = await svc.claim_ticket(1, t.ticket_number, staff_id=99)
    assert claimed.claimed_by == 99
    with pytest.raises(TicketError):
        await svc.claim_ticket(1, t.ticket_number, staff_id=100)

    unclaimed = await svc.unclaim_ticket(1, t.ticket_number)
    assert unclaimed.claimed_by is None

    closed = await svc.close_ticket(1, t.ticket_number, reason="Resolved")
    assert closed.status == "CLOSED" and closed.close_reason == "Resolved"

    # Feedback validation & duplicate prevention (while CLOSED)
    with pytest.raises(TicketError):
        await svc.submit_feedback(1, t.ticket_number, user_id=999, rating=5)  # not creator
    with pytest.raises(TicketError):
        await svc.submit_feedback(1, t.ticket_number, user_id=50, rating=6)  # out of range

    fb = await svc.submit_feedback(1, t.ticket_number, user_id=50, rating=5, comment="Great!")
    assert fb.rating == 5
    with pytest.raises(TicketError):
        await svc.submit_feedback(1, t.ticket_number, user_id=50, rating=4)

    cnt, avg = await svc.get_feedback_stats(1)
    assert cnt == 1 and avg == 5.0

    reopened = await svc.reopen_ticket(1, t.ticket_number)
    assert reopened.status == "OPEN" and reopened.closed_at is None

    deleted = await svc.delete_ticket(1, t.ticket_number)
    assert deleted.status == "DELETED"
    with pytest.raises(TicketError):
        await svc.close_ticket(1, t.ticket_number)

    await db.close()


def test_html_transcript_sanitization() -> None:
    msgs = [
        TranscriptMessage(
            author_name='<script>alert("xss")</script>',
            author_id=1,
            content='Hello <img src=x onerror=alert(1)>',
            timestamp="2026-12-26 01:00:00",
            attachments=(('bad"name.png', "https://cdn.example.com/a.png"), ("js", "javascript:alert(1)")),
        )
    ]
    out = build_html_transcript("Test <Guild>", 1, msgs)
    assert "<script>" not in out
    assert "<img" not in out
    assert "javascript:alert(1)" not in out
    assert "&lt;script&gt;" in out
    assert 'href="https://cdn.example.com/a.png"' in out


@pytest.mark.asyncio
async def test_stale_cleanup_concurrent_transitions_and_feedback_eligibility(tmp_path: Path) -> None:
    db = Database(tmp_path / "t_hard.db")
    await db.connect()
    await db.initialize()
    svc = TicketService(db)

    # 1. Stale reservation cleanup
    r1 = await svc.reserve_ticket(1, creator_id=50)
    await db.execute(
        "UPDATE tickets SET created_at = datetime('now', '-10 minutes') WHERE guild_id = 1 AND ticket_number = ?",
        (r1.ticket_number,),
    )
    assert await svc.cleanup_stale_reservations(1, expiry_minutes=5) == 1
    assert await svc.cleanup_stale_reservations(1, expiry_minutes=5) == 0  # idempotent
    with pytest.raises(TicketError):
        await svc.finalize_ticket(1, r1.ticket_number, channel_id=1234)

    # 2. Feedback rejected for RESERVED
    r2 = await svc.reserve_ticket(1, creator_id=50)
    with pytest.raises(TicketError):
        await svc.submit_feedback(1, r2.ticket_number, user_id=50, rating=5)

    await svc.finalize_ticket(1, r2.ticket_number, channel_id=5555)

    # 3. Concurrent claim / close / delete
    claim_res = await asyncio.gather(
        svc.claim_ticket(1, r2.ticket_number, staff_id=10),
        svc.claim_ticket(1, r2.ticket_number, staff_id=11),
        return_exceptions=True,
    )
    assert sum(1 for r in claim_res if not isinstance(r, Exception)) == 1

    close_res = await asyncio.gather(
        svc.close_ticket(1, r2.ticket_number, "done"),
        svc.close_ticket(1, r2.ticket_number, "done"),
        return_exceptions=True,
    )
    assert sum(1 for r in close_res if not isinstance(r, Exception)) == 1

    del_res = await asyncio.gather(
        svc.delete_ticket(1, r2.ticket_number),
        svc.delete_ticket(1, r2.ticket_number),
        return_exceptions=True,
    )
    assert sum(1 for r in del_res if not isinstance(r, Exception)) == 1

    # Feedback rejected for DELETED
    with pytest.raises(TicketError):
        await svc.submit_feedback(1, r2.ticket_number, user_id=50, rating=5)

    await db.close()


def test_empty_and_large_transcript() -> None:
    empty = build_html_transcript("Guild", 1, [])
    assert "No messages in this ticket." in empty

    large_msgs = [
        TranscriptMessage(author_name=f"User{i}", author_id=i, content=f"Message {i}", timestamp="2026-12-26")
        for i in range(500)
    ]
    large = build_html_transcript("Guild", 2, large_msgs)
    assert "Message 0" in large and "Message 499" in large


@pytest.mark.asyncio
async def test_tickets_cog_loading_commands_and_persistent_views(tmp_path: Path) -> None:
    from discord.ext import commands
    from tsukina.ui.ticket_views import TicketControlView, TicketPanelView

    db = Database(tmp_path / "t_cog.db")
    await db.connect()
    await db.initialize()

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    await bot.load_extension("tsukina.cogs.tickets")

    assert "ticket" in {c.name for c in bot.commands}
    assert len(bot.persistent_views) == 2
    assert any(isinstance(v, TicketPanelView) and v.timeout is None for v in bot.persistent_views)
    assert any(isinstance(v, TicketControlView) and v.timeout is None for v in bot.persistent_views)

    await db.close()
    await bot.close()


@pytest.mark.asyncio
async def test_ticket_channel_creation_failure_cleanup_and_staff_checks(tmp_path: Path) -> None:
    from unittest.mock import AsyncMock, MagicMock
    from tsukina.ui.ticket_views import TicketControlView, create_ticket_channel_and_open

    db = Database(tmp_path / "t_ui.db")
    await db.connect()
    await db.initialize()
    svc = TicketService(db)

    guild = MagicMock(spec=discord.Guild, id=1)
    guild.default_role = MagicMock(spec=discord.Role, id=0)
    guild.me = MagicMock(spec=discord.Member, id=1)
    guild.me.guild_permissions = discord.Permissions(manage_channels=True)
    guild.get_channel = lambda cid: None
    guild.get_role = lambda rid: None

    creator = MagicMock(spec=discord.Member, id=50, roles=[])
    creator.mention = "<@50>"
    creator.guild_permissions = discord.Permissions.none()

    # 1. Channel creation failure releases reservation
    resp = MagicMock(status=500, reason="Error")
    guild.create_text_channel = AsyncMock(side_effect=discord.HTTPException(resp, "fail"))
    with pytest.raises(discord.HTTPException):
        await create_ticket_channel_and_open(guild, creator, svc)
    assert await svc.get_ticket(1, 1) is None

    # 2. Successful channel creation sets private overwrites
    new_chan = MagicMock(spec=discord.TextChannel, id=9001)
    new_chan.mention = "<#9001>"
    new_chan.send = AsyncMock()
    guild.create_text_channel = AsyncMock(return_value=new_chan)

    ticket, chan = await create_ticket_channel_and_open(guild, creator, svc, subject="Need help")
    assert ticket.status == "OPEN" and chan.id == 9001
    overwrites = guild.create_text_channel.call_args.kwargs["overwrites"]
    assert overwrites[guild.default_role].view_channel is False
    assert overwrites[creator].view_channel is True

    # 3. Non-staff cannot claim ticket
    ctrl = TicketControlView(svc)
    inter = MagicMock(spec=discord.Interaction, guild=guild, channel=new_chan, user=creator)
    inter.response = MagicMock(send_message=AsyncMock())
    await ctrl.claim_btn.callback(inter)
    assert inter.response.send_message.call_args.kwargs["embed"].title == "Staff Only"

    await db.close()


@pytest.mark.asyncio
async def test_ticket_cooldown_cross_guild_config_and_api_failures(tmp_path: Path) -> None:
    from unittest.mock import AsyncMock, MagicMock
    from discord.ext import commands
    from tsukina.cogs.tickets.cog import Tickets
    from tsukina.ui.ticket_views import TicketConfigPanelView

    db = Database(tmp_path / "t_hard2.db")
    await db.connect()
    await db.initialize()
    svc = TicketService(db)

    # 1. Per-user, per-guild cooldown enforcement
    await svc.update_config(1, max_open_per_user=5, cooldown_seconds=60)
    t1 = await svc.reserve_ticket(1, creator_id=50)
    with pytest.raises(TicketError, match="Please wait 60s"):
        await svc.reserve_ticket(1, creator_id=50)

    # Different user in same guild is not blocked
    t2 = await svc.reserve_ticket(1, creator_id=51)
    assert t2.ticket_number == 2

    # Same user in different guild is not blocked
    t_g2 = await svc.reserve_ticket(2, creator_id=50)
    assert t_g2.ticket_number == 1

    # Releasing reservation frees cooldown
    await svc.release_reservation(1, t1.ticket_number)
    t1_retry = await svc.reserve_ticket(1, creator_id=50)
    assert t1_retry.ticket_number == 2 or t1_retry.ticket_number == 3

    # 2. Cross-guild role/channel rejection & DB failure in TicketConfigPanelView
    guild1 = MagicMock(spec=discord.Guild, id=1, name="G1")
    guild2 = MagicMock(spec=discord.Guild, id=2, name="G2")
    cfg_view = TicketConfigPanelView(author_id=100, guild=guild1, service=svc)
    admin = MagicMock(spec=discord.Interaction, user=MagicMock(id=100))
    admin.response = MagicMock(send_message=AsyncMock(), edit_message=AsyncMock())

    cfg_view.role_select._values = [MagicMock(id=99, guild=guild2)]
    await cfg_view._on_support_role(admin)
    assert admin.response.send_message.call_args.kwargs["embed"].title == "Invalid Role"

    cfg_view.log_select._values = [MagicMock(id=88, guild=guild2)]
    await cfg_view._on_log_channel(admin)
    assert admin.response.send_message.call_args.kwargs["embed"].title == "Invalid Channel"

    # 3. Discord API failures in ticket_add / remove / rename
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Tickets(bot)

    await svc.finalize_ticket(1, t2.ticket_number, channel_id=7001)
    resp = MagicMock(status=403, reason="Forbidden")
    chan = MagicMock(spec=discord.TextChannel, id=7001)
    chan.set_permissions = AsyncMock(side_effect=discord.HTTPException(resp, "no perms"))
    chan.edit = AsyncMock(side_effect=discord.HTTPException(resp, "no perms"))

    ctx = MagicMock(spec=commands.Context, guild=guild1, channel=chan)
    ctx.author = MagicMock(spec=discord.Member, id=100)
    ctx.author.guild_permissions = discord.Permissions(administrator=True)
    ctx.send = AsyncMock()

    target_m = MagicMock(spec=discord.Member, id=50)
    await cog.ticket_add.callback(cog, ctx, target_m)
    assert ctx.send.call_args.kwargs["embed"].title == "Permission Error"

    await cog.ticket_remove.callback(cog, ctx, target_m)
    assert ctx.send.call_args.kwargs["embed"].title == "Permission Error"

    await cog.ticket_rename.callback(cog, ctx, name="new-name")
    assert ctx.send.call_args.kwargs["embed"].title == "Rename Failed"

    await db.close()
    await bot.close()


@pytest.mark.asyncio
async def test_close_hides_channel_and_reopen_restores_with_rollback(tmp_path: Path) -> None:
    from unittest.mock import AsyncMock, MagicMock
    from tsukina.ui.ticket_views import close_and_hide_ticket, reopen_and_show_ticket

    db = Database(tmp_path / "t_hide.db")
    await db.connect()
    await db.initialize()
    svc = TicketService(db)

    r = await svc.reserve_ticket(1, creator_id=50)
    ticket = await svc.finalize_ticket(1, r.ticket_number, channel_id=9001)

    creator = MagicMock(spec=discord.Member, id=50)
    guild = MagicMock(spec=discord.Guild, id=1)
    guild.get_member = lambda uid: creator if uid == 50 else None

    chan = MagicMock(spec=discord.TextChannel, id=9001)
    chan.set_permissions = AsyncMock()
    chan.delete = AsyncMock()

    # 1. Close hides channel from creator without deleting channel
    closed = await close_and_hide_ticket(guild, chan, ticket, svc, creator, reason="done")
    assert closed.status == "CLOSED"
    chan.delete.assert_not_awaited()
    chan.set_permissions.assert_awaited_once()
    assert chan.set_permissions.call_args.kwargs["view_channel"] is False

    # 2. Reopen restores creator access
    chan.set_permissions.reset_mock()
    reopened = await reopen_and_show_ticket(guild, chan, closed, svc, creator)
    assert reopened.status == "OPEN"
    assert chan.set_permissions.call_args.kwargs["view_channel"] is True
    assert chan.set_permissions.call_args.kwargs["send_messages"] is True

    # 3. Permission failure rolls back DB state
    resp = MagicMock(status=403, reason="Forbidden")
    chan.set_permissions = AsyncMock(side_effect=discord.HTTPException(resp, "no perms"))
    with pytest.raises(discord.HTTPException):
        await close_and_hide_ticket(guild, chan, reopened, svc, creator, reason="fail")
    assert (await svc.get_ticket(1, r.ticket_number)).status == "OPEN"

    await db.close()


@pytest.mark.asyncio
async def test_transcript_persistence_log_channel_and_versions(tmp_path: Path) -> None:
    from datetime import datetime, timezone
    from unittest.mock import AsyncMock, MagicMock
    from tsukina.ui.ticket_views import close_and_hide_ticket, reopen_and_show_ticket

    db = Database(tmp_path / "t_trans.db")
    await db.connect()
    await db.initialize()
    svc = TicketService(db)
    await svc.update_config(1, log_channel_id=888)

    r = await svc.reserve_ticket(1, creator_id=50)
    ticket = await svc.finalize_ticket(1, r.ticket_number, channel_id=9001)

    creator = MagicMock(spec=discord.Member, id=50)
    creator.mention = "<@50>"
    log_chan = MagicMock(spec=discord.TextChannel, id=888)
    log_chan.send = AsyncMock()

    guild = MagicMock(spec=discord.Guild, id=1, name="Tsukina")
    guild.get_member = lambda uid: creator if uid == 50 else None
    guild.get_channel = lambda cid: log_chan if cid == 888 else None

    msg1 = MagicMock(
        author=creator,
        content="First <script>msg</script>",
        created_at=datetime(2026, 12, 26, 2, 0, tzinfo=timezone.utc),
        attachments=[],
    )

    async def _history(**kwargs):
        yield msg1

    chan = MagicMock(spec=discord.TextChannel, id=9001)
    chan.set_permissions = AsyncMock()
    chan.history = _history

    # 1. Close generates transcript v1 and sends to log channel
    closed = await close_and_hide_ticket(guild, chan, ticket, svc, creator, reason="done")
    assert closed.status == "CLOSED"
    log_chan.send.assert_awaited_once()
    t1 = await svc.get_latest_transcript(1, r.ticket_number)
    assert t1 is not None and t1["message_count"] == 1
    assert "&lt;script&gt;" in t1["transcript_html"]

    # 2. Reopen + second close creates transcript v2, even if log channel fails
    reopened = await reopen_and_show_ticket(guild, chan, closed, svc, creator)
    resp = MagicMock(status=403, reason="Forbidden")
    log_chan.send = AsyncMock(side_effect=discord.HTTPException(resp, "no perms"))
    await close_and_hide_ticket(guild, chan, reopened, svc, creator, reason="done 2")
    versions = await svc.list_transcripts(1, r.ticket_number)
    assert len(versions) == 2

    # 3. Deleting ticket preserves transcript history
    await svc.delete_ticket(1, r.ticket_number)
    assert len(await svc.list_transcripts(1, r.ticket_number)) == 2

    await db.close()


@pytest.mark.asyncio
async def test_ticket_feedback_ui_dm_and_staff_review(tmp_path: Path) -> None:
    from unittest.mock import AsyncMock, MagicMock
    from discord.ext import commands
    from tsukina.cogs.tickets.cog import Tickets
    from tsukina.ui.ticket_views import TicketFeedbackModal, TicketFeedbackView, close_and_hide_ticket

    db = Database(tmp_path / "t_fb.db")
    await db.connect()
    await db.initialize()
    svc = TicketService(db)

    r = await svc.reserve_ticket(1, creator_id=50)
    t = await svc.finalize_ticket(1, r.ticket_number, channel_id=9001)

    creator = MagicMock(spec=discord.Member, id=50)
    creator.send = AsyncMock()
    guild = MagicMock(spec=discord.Guild, id=1, name="Tsukina")
    guild.get_member = lambda uid: creator if uid == 50 else None
    guild.get_channel = lambda cid: None

    async def _empty_hist(**kwargs):
        if False:
            yield None

    chan = MagicMock(spec=discord.TextChannel, id=9001)
    chan.set_permissions = AsyncMock()
    chan.history = _empty_hist

    # 1. Close sends feedback DM prompt
    await close_and_hide_ticket(guild, chan, t, svc, creator, reason="done")
    creator.send.assert_awaited_once()
    fb_view = creator.send.call_args.kwargs["view"]
    assert isinstance(fb_view, TicketFeedbackView)

    # 2. Unauthorized user rejected by TicketFeedbackView
    other = MagicMock(spec=discord.Interaction, user=MagicMock(id=999))
    other.response = MagicMock(send_message=AsyncMock())
    assert await fb_view.interaction_check(other) is False

    # 3. Modal submission with empty comment succeeds; duplicate fails
    modal = TicketFeedbackModal(svc, 1, r.ticket_number, rating=5)
    modal.comment_input._value = "   "
    owner = MagicMock(spec=discord.Interaction, user=creator)
    owner.response = MagicMock(send_message=AsyncMock())
    await modal.on_submit(owner)
    assert owner.response.send_message.call_args.kwargs["embed"].title == "Thank You!"

    await modal.on_submit(owner)
    assert owner.response.send_message.call_args.kwargs["embed"].title == "Feedback Not Saved"

    # 4. /ticket feedback command with rating filter
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Tickets(bot)

    ctx = MagicMock(spec=commands.Context, guild=guild)
    ctx.send = AsyncMock()
    await cog.ticket_feedback.callback(cog, ctx, 5)
    embed = ctx.send.call_args.kwargs["embed"]
    assert "5.0/5 (1 total)" in (embed.description or "")
    assert len(embed.fields) == 1

    await cog.ticket_feedback.callback(cog, ctx, 9)
    assert ctx.send.call_args.kwargs["embed"].title == "Invalid Filter"

    await db.close()
    await bot.close()
