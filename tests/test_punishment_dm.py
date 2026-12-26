"""Tests for Phase 8 Professional Punishment DM System."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from tsukina.database import Database
from tsukina.services.punishment_service import PunishmentService, build_event_id
from tsukina.ui.embeds import punishment_dm_embed


def _make_member(uid: int = 50, *, role_pos: int = 2) -> MagicMock:
    m = MagicMock(spec=discord.Member)
    m.id = uid
    m.guild_permissions = discord.Permissions.none()
    m.top_role = MagicMock(spec=discord.Role)
    m.top_role.position = role_pos
    m.top_role.__le__ = lambda self, other: role_pos <= other.position
    m.top_role.__gt__ = lambda self, other: role_pos > other.position
    m.send = AsyncMock()
    m.timeout = AsyncMock()
    m.kick = AsyncMock()
    m.ban = AsyncMock()
    return m


def _make_guild(gid: int = 1) -> MagicMock:
    g = MagicMock(spec=discord.Guild)
    g.id = gid
    g.name = "Tsukina Test Server"
    g.owner_id = 999
    g.me = _make_member(1, role_pos=10)
    g.me.guild_permissions = discord.Permissions.all()
    g.unban = AsyncMock()
    return g


@pytest.mark.parametrize("ptype,expected_title,dur,dur_str", [
    ("warn", "You have received a warning", None, None),
    ("timeout", "You have received a timeout", 600, "10m"),
    ("kick", "You have been kicked", None, None),
    ("ban", "You have been banned", None, None),
    ("softban", "You have been softbanned", None, None),
])
def test_punishment_dm_embed_layouts(ptype: str, expected_title: str, dur: int | None, dur_str: str | None) -> None:
    embed = punishment_dm_embed(
        punishment_type=ptype,
        server_name="Tsukina Test Server",
        violation_display="Spam",
        reason="Message rate exceeded spam threshold.",
        case_id=42,
        duration_seconds=dur,
        duration_formatted=dur_str,
    )
    assert embed.title == expected_title
    assert "Tsukina Test Server" in (embed.description or "")
    assert embed.footer.text == "TSUKINA • AUTOMATED MODERATION"
    assert embed.timestamp is not None

    fields = {f.name: f.value for f in embed.fields}
    assert fields["Punishment"] == ptype.title()
    assert fields["Violation"] == "Spam"
    assert fields["Reason"] == "Message rate exceeded spam threshold."
    assert fields["Case ID"] == "#42"
    assert fields["Server"] == "Tsukina Test Server"
    if dur is not None:
        assert fields["Duration"] == dur_str
    else:
        assert "Duration" not in fields


@pytest.mark.asyncio
async def test_dm_delivery_dedup_failures_and_separate_events(tmp_path: Path) -> None:
    db = Database(tmp_path / "dm.db")
    await db.connect()
    await db.initialize()
    svc = PunishmentService(db)
    await svc.set_config(
        guild_id=1,
        violation_type="spam",
        punishment_type="timeout",
        duration_seconds=600,
        updated_by=10,
    )

    guild = _make_guild(1)
    target = _make_member(50)

    # 1. Successful punishment sends 1 embed DM
    e1 = build_event_id(1, 50, "spam", "1")
    r1 = await svc.enforce_punishment(guild, target, "spam", "spamming", event_id=e1)
    assert r1.executed is True and r1.dm_sent is True
    assert target.send.await_count == 1
    assert target.send.call_args.kwargs["embed"].title == "You have received a timeout"

    # 2. Duplicate event_id does not send duplicate DM
    r1_dup = await svc.enforce_punishment(guild, target, "spam", "spamming", event_id=e1)
    assert r1_dup.executed is False
    assert target.send.await_count == 1

    # 3. Separate event sends another DM
    e2 = build_event_id(1, 50, "spam", "2")
    r2 = await svc.enforce_punishment(guild, target, "spam", "spamming again", event_id=e2)
    assert r2.executed is True and r2.dm_sent is True
    assert target.send.await_count == 2

    # 4. DM Forbidden does not reverse punishment
    resp = MagicMock(status=403, reason="Forbidden")
    target.send = AsyncMock(side_effect=discord.Forbidden(resp, "Cannot send messages to this user"))
    e3 = build_event_id(1, 50, "spam", "3")
    r3 = await svc.enforce_punishment(guild, target, "spam", "spamming 3", event_id=e3)
    assert r3.executed is True and r3.dm_sent is False and r3.case_id is not None

    # 5. Failed or UNKNOWN enforcement sends no DM
    target.send = AsyncMock()
    target.timeout = AsyncMock(side_effect=asyncio.TimeoutError())
    e4 = build_event_id(1, 50, "spam", "4")
    r4 = await svc.enforce_punishment(guild, target, "spam", "spamming 4", event_id=e4)
    assert r4.executed is False
    target.send.assert_not_awaited()

    await db.close()
