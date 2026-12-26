"""Tests for Phase 11.1 Leveling System Foundation."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tsukina.database import Database
from tsukina.services.leveling_service import (
    LevelingService,
    level_from_xp,
    total_xp_for_level,
    xp_for_level,
)


def test_xp_progression_and_exact_boundaries() -> None:
    assert xp_for_level(0) == 100
    assert xp_for_level(1) == 155
    assert total_xp_for_level(1) == 100
    assert total_xp_for_level(2) == 255

    assert level_from_xp(0) == 0
    assert level_from_xp(99) == 0
    assert level_from_xp(100) == 1
    assert level_from_xp(254) == 1
    assert level_from_xp(255) == 2


@pytest.mark.asyncio
async def test_award_xp_cooldown_antispam_concurrency_and_isolation(tmp_path: Path) -> None:
    db = Database(tmp_path / "lvl.db")
    await db.connect()
    await db.initialize()
    svc = LevelingService(db)

    # Disabled by default
    r_off = await svc.award_xp(1, 50, content="hello")
    assert r_off.awarded is False

    await svc.update_config(1, enabled=True, min_xp=20, max_xp=20, cooldown_seconds=60)

    # Concurrent awards for same user -> only 1 succeeds due to cooldown
    res = await asyncio.gather(
        svc.award_xp(1, 50, content="msg one"),
        svc.award_xp(1, 50, content="msg two"),
    )
    assert sum(1 for r in res if r.awarded) == 1

    # Duplicate content blocked even if cooldown expired
    await db.execute("UPDATE member_xp SET last_xp_at = datetime('now', '-5 minutes') WHERE guild_id = 1 AND user_id = 50")
    r_dup = await svc.award_xp(1, 50, content="  MSG ONE ")
    assert r_dup.awarded is False

    # Guild isolation
    await svc.update_config(2, enabled=True, min_xp=10, max_xp=10)
    r_g2 = await svc.award_xp(2, 50, content="msg one")
    assert r_g2.awarded is True and r_g2.total_xp == 10
    assert (await svc.get_rank(1, 50)).xp == 20

    await db.close()


@pytest.mark.asyncio
async def test_cooldown_and_duplicate_protection_deterministic(tmp_path: Path) -> None:
    db = Database(tmp_path / "leveling_det.db")
    await db.connect()
    await db.initialize()

    clock = [1000.0]
    svc = LevelingService(db, max_cache_entries=2, now_fn=lambda: clock[0])
    await svc.update_config(1, enabled=True, min_xp=20, max_xp=20, cooldown_seconds=60)
    await svc.update_config(2, enabled=True, min_xp=20, max_xp=20, cooldown_seconds=60)

    # 1. First eligible message awards XP
    r1 = await svc.award_xp(1, 10, content="Hello world")
    assert r1.awarded is True
    assert r1.total_xp == 20

    # 2. Immediate second different message blocked by cooldown
    clock[0] = 1005.0
    r2 = await svc.award_xp(1, 10, content="Different message")
    assert r2.awarded is False
    assert r2.total_xp == 20

    # 3. Cooldown expiration allows a new, different message
    clock[0] = 1060.0
    r3 = await svc.award_xp(1, 10, content="Another message")
    assert r3.awarded is True
    assert r3.total_xp == 40

    # 4. Identical message blocked after cooldown expiration
    clock[0] = 1125.0
    r4 = await svc.award_xp(1, 10, content="Another message")
    assert r4.awarded is False

    # 5. Normalized duplicate content (case and whitespace variations)
    r5 = await svc.award_xp(1, 10, content="  ANOTHER   message  ")
    assert r5.awarded is False

    # 6. Different users and different guilds remain isolated
    r_other_user = await svc.award_xp(1, 20, content="Another message")
    r_other_guild = await svc.award_xp(2, 10, content="Another message")
    assert r_other_user.awarded is True
    assert r_other_guild.awarded is True

    # 7. Concurrent message processing cannot bypass cooldown
    clock[0] = 1200.0
    concurrent_results = await asyncio.gather(
        svc.award_xp(1, 30, content="Concurrent A"),
        svc.award_xp(1, 30, content="Concurrent B"),
        svc.award_xp(1, 30, content="Concurrent C"),
    )
    assert sum(1 for res in concurrent_results if res.awarded) == 1

    # 8. LRU cache eviction does not break cooldown enforcement
    clock[0] = 1210.0
    # (1, 10) was evicted when (1, 20), (2, 10), (1, 30) were added (max_cache_entries=2)
    # Cooldown for (1, 30) is still enforced in SQLite even if evicted
    await svc.award_xp(1, 40, content="Evict A")
    await svc.award_xp(1, 50, content="Evict B")
    r_after_evict = await svc.award_xp(1, 30, content="Post-evict message")
    assert r_after_evict.awarded is False

    await db.close()


@pytest.mark.asyncio
async def test_rank_leaderboard_admin_xp_and_rewards(tmp_path: Path) -> None:
    db = Database(tmp_path / "lvl_admin.db")
    await db.connect()
    await db.initialize()
    # Idempotent re-init
    await db.initialize()
    svc = LevelingService(db)

    with pytest.raises(ValueError):
        await svc.update_config(1, min_xp=50, max_xp=10)

    await svc.add_xp(1, 10, 300)
    await svc.add_xp(1, 20, 150)
    await svc.remove_xp(1, 20, 999)  # clamps to 0
    assert (await svc.get_rank(1, 20)).xp == 0

    lb = await svc.get_leaderboard(1, limit=10)
    assert [m.user_id for m in lb] == [10, 20]
    assert lb[0].rank == 1 and lb[0].level == 2

    await svc.set_reward(1, 5, 9999)
    assert await svc.list_rewards(1) == [(5, 9999)]
    assert await svc.remove_reward(1, 5) is True

    await svc.reset_xp(1, 10)
    assert (await svc.get_rank(1, 10)).xp == 0

    await db.close()


@pytest.mark.asyncio
async def test_cooldown_and_duplicate_protection_deterministic(tmp_path: Path) -> None:
    db = Database(tmp_path / "leveling_det.db")
    await db.connect()
    await db.initialize()

    clock = [1000.0]
    svc = LevelingService(db, max_cache_entries=2, now_fn=lambda: clock[0])
    await svc.update_config(1, enabled=True, min_xp=20, max_xp=20, cooldown_seconds=60)
    await svc.update_config(2, enabled=True, min_xp=20, max_xp=20, cooldown_seconds=60)

    # 1. First eligible message awards XP
    r1 = await svc.award_xp(1, 10, content="Hello world")
    assert r1.awarded is True
    assert r1.total_xp == 20

    # 2. Immediate second different message blocked by cooldown
    clock[0] = 1005.0
    r2 = await svc.award_xp(1, 10, content="Different message")
    assert r2.awarded is False
    assert r2.total_xp == 20

    # 3. Cooldown expiration allows a new, different message
    clock[0] = 1060.0
    r3 = await svc.award_xp(1, 10, content="Another message")
    assert r3.awarded is True
    assert r3.total_xp == 40

    # 4. Identical message blocked after cooldown expiration
    clock[0] = 1125.0
    r4 = await svc.award_xp(1, 10, content="Another message")
    assert r4.awarded is False

    # 5. Normalized duplicate content (case and whitespace variations)
    r5 = await svc.award_xp(1, 10, content="  ANOTHER   message  ")
    assert r5.awarded is False

    # 6. Different users and different guilds remain isolated
    r_other_user = await svc.award_xp(1, 20, content="Another message")
    r_other_guild = await svc.award_xp(2, 10, content="Another message")
    assert r_other_user.awarded is True
    assert r_other_guild.awarded is True

    # 7. Concurrent message processing cannot bypass cooldown
    clock[0] = 1200.0
    concurrent_results = await asyncio.gather(
        svc.award_xp(1, 30, content="Concurrent A"),
        svc.award_xp(1, 30, content="Concurrent B"),
        svc.award_xp(1, 30, content="Concurrent C"),
    )
    assert sum(1 for res in concurrent_results if res.awarded) == 1

    # 8. LRU cache eviction does not break cooldown enforcement
    clock[0] = 1210.0
    # (1, 10) was evicted when (1, 20), (2, 10), (1, 30) were added (max_cache_entries=2)
    # Cooldown for (1, 30) is still enforced in SQLite even if evicted
    await svc.award_xp(1, 40, content="Evict A")
    await svc.award_xp(1, 50, content="Evict B")
    r_after_evict = await svc.award_xp(1, 30, content="Post-evict message")
    assert r_after_evict.awarded is False

    await db.close()


@pytest.mark.asyncio
async def test_leveling_cog_listener_announcements_and_commands(tmp_path: Path) -> None:
    from unittest.mock import AsyncMock, MagicMock
    import discord
    from discord.ext import commands
    from tsukina.cogs.leveling.cog import Leveling

    db = Database(tmp_path / "lvl_cog.db")
    await db.connect()
    await db.initialize()

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    await bot.load_extension("tsukina.cogs.leveling")
    assert {"rank", "leaderboard", "levels"}.issubset({c.name for c in bot.commands})

    cog = bot.get_cog("Leveling")
    assert isinstance(cog, Leveling)

    await cog.service.update_config(1, enabled=True, min_xp=100, max_xp=100, cooldown_seconds=0)

    chan = MagicMock(spec=discord.TextChannel, id=200)
    chan.send = AsyncMock()
    guild = MagicMock(spec=discord.Guild, id=1)
    guild.name = "Tsukina"
    guild.me = MagicMock(spec=discord.Member)
    guild.me.guild_permissions = discord.Permissions.none()
    guild.get_channel = lambda cid: chan if cid == 200 else None

    author = MagicMock(spec=discord.Member, id=50, guild=guild, bot=False, display_name="Alice", name="Alice")
    author.mention = "<@50>"
    author.display_avatar = None
    author.__str__ = lambda self: "Alice#0001"

    bot.get_context = AsyncMock(return_value=MagicMock(valid=False))  # type: ignore[method-assign]

    # 1. Valid message awards 100 XP -> Level 1 announcement
    msg = MagicMock(spec=discord.Message, guild=guild, author=author, channel=chan, webhook_id=None, content="hello world")
    await cog.on_message(msg)
    chan.send.assert_awaited_once()
    assert "Level Up!" == chan.send.call_args.kwargs["embed"].title

    # 2. Bot message ignored
    author.bot = True
    await cog.on_message(msg)
    assert chan.send.await_count == 1
    author.bot = False

    # 3. /rank, /leaderboard, /levels
    ctx = MagicMock(spec=commands.Context, guild=guild, author=author)
    ctx.send = AsyncMock()
    await cog.rank.callback(cog, ctx, None)
    assert "Rank — Alice" == ctx.send.call_args.kwargs["embed"].title

    await cog.leaderboard.callback(cog, ctx, 1)
    assert "Leaderboard — Tsukina" in ctx.send.call_args.kwargs["embed"].title

    await cog.levels.callback(cog, ctx)
    assert ctx.send.call_args.kwargs["embed"].title == "Level Progression"

    await db.close()


@pytest.mark.asyncio
async def test_cooldown_and_duplicate_protection_deterministic(tmp_path: Path) -> None:
    db = Database(tmp_path / "leveling_det.db")
    await db.connect()
    await db.initialize()

    clock = [1000.0]
    svc = LevelingService(db, max_cache_entries=2, now_fn=lambda: clock[0])
    await svc.update_config(1, enabled=True, min_xp=20, max_xp=20, cooldown_seconds=60)
    await svc.update_config(2, enabled=True, min_xp=20, max_xp=20, cooldown_seconds=60)

    # 1. First eligible message awards XP
    r1 = await svc.award_xp(1, 10, content="Hello world")
    assert r1.awarded is True
    assert r1.total_xp == 20

    # 2. Immediate second different message blocked by cooldown
    clock[0] = 1005.0
    r2 = await svc.award_xp(1, 10, content="Different message")
    assert r2.awarded is False
    assert r2.total_xp == 20

    # 3. Cooldown expiration allows a new, different message
    clock[0] = 1060.0
    r3 = await svc.award_xp(1, 10, content="Another message")
    assert r3.awarded is True
    assert r3.total_xp == 40

    # 4. Identical message blocked after cooldown expiration
    clock[0] = 1125.0
    r4 = await svc.award_xp(1, 10, content="Another message")
    assert r4.awarded is False

    # 5. Normalized duplicate content (case and whitespace variations)
    r5 = await svc.award_xp(1, 10, content="  ANOTHER   message  ")
    assert r5.awarded is False

    # 6. Different users and different guilds remain isolated
    r_other_user = await svc.award_xp(1, 20, content="Another message")
    r_other_guild = await svc.award_xp(2, 10, content="Another message")
    assert r_other_user.awarded is True
    assert r_other_guild.awarded is True

    # 7. Concurrent message processing cannot bypass cooldown
    clock[0] = 1200.0
    concurrent_results = await asyncio.gather(
        svc.award_xp(1, 30, content="Concurrent A"),
        svc.award_xp(1, 30, content="Concurrent B"),
        svc.award_xp(1, 30, content="Concurrent C"),
    )
    assert sum(1 for res in concurrent_results if res.awarded) == 1

    # 8. LRU cache eviction does not break cooldown enforcement
    clock[0] = 1210.0
    # (1, 10) was evicted when (1, 20), (2, 10), (1, 30) were added (max_cache_entries=2)
    # Cooldown for (1, 30) is still enforced in SQLite even if evicted
    await svc.award_xp(1, 40, content="Evict A")
    await svc.award_xp(1, 50, content="Evict B")
    r_after_evict = await svc.award_xp(1, 30, content="Post-evict message")
    assert r_after_evict.awarded is False

    await db.close()


    await bot.close()


@pytest.mark.asyncio
async def test_leveling_admin_commands_and_role_rewards(tmp_path: Path) -> None:
    from unittest.mock import AsyncMock, MagicMock
    import discord
    from discord.ext import commands
    from tsukina.cogs.leveling.cog import Leveling

    db = Database(tmp_path / "lvl_rewards.db")
    await db.connect()
    await db.initialize()

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default(), help_command=None)
    bot.db = db  # type: ignore[attr-defined]
    cog = Leveling(bot)

    bot_role = MagicMock(spec=discord.Role, position=10)
    r1 = MagicMock(spec=discord.Role, id=101, position=2)
    r1.is_default = lambda: False
    r1.managed = False
    r1.__ge__ = lambda self, other: 2 >= other.position
    r2 = MagicMock(spec=discord.Role, id=102, position=3)
    r2.is_default = lambda: False
    r2.managed = False
    r2.__ge__ = lambda self, other: 3 >= other.position
    high_role = MagicMock(spec=discord.Role, id=103, position=15)
    high_role.is_default = lambda: False
    high_role.managed = False
    high_role.__ge__ = lambda self, other: 15 >= other.position

    guild = MagicMock(spec=discord.Guild, id=1)
    guild.name = "Tsukina"
    guild.me = MagicMock(spec=discord.Member)
    guild.me.guild_permissions = discord.Permissions.none()
    guild.me = MagicMock(spec=discord.Member)
    guild.me.guild_permissions = discord.Permissions(manage_roles=True)
    guild.me.top_role = bot_role
    guild.get_role = lambda rid: {101: r1, 102: r2, 103: high_role}.get(rid)
    r1.guild = guild
    r2.guild = guild
    high_role.guild = guild

    await cog.service.set_reward(1, 1, 101)
    await cog.service.set_reward(1, 2, 102)
    await cog.service.set_reward(1, 3, 999)  # deleted role

    member = MagicMock(spec=discord.Member, id=50, guild=guild, roles=[])
    member.mention = "<@50>"
    member.add_roles = AsyncMock()

    # Multi-level jump (0 -> 3) assigns r1 and r2, skips deleted 999
    assigned = await cog.assign_level_rewards(member, 0, 3)
    assert assigned == [101, 102]
    member.add_roles.assert_awaited_once()

    # Hierarchy check rejects high_role in /leveling rewards
    ctx = MagicMock(spec=commands.Context, guild=guild)
    ctx.send = AsyncMock()
    await cog.leveling_rewards.callback(cog, ctx, 4, high_role)
    assert ctx.send.call_args.kwargs["embed"].title == "Invalid Role"

    await db.close()


@pytest.mark.asyncio
async def test_cooldown_and_duplicate_protection_deterministic(tmp_path: Path) -> None:
    db = Database(tmp_path / "leveling_det.db")
    await db.connect()
    await db.initialize()

    clock = [1000.0]
    svc = LevelingService(db, max_cache_entries=2, now_fn=lambda: clock[0])
    await svc.update_config(1, enabled=True, min_xp=20, max_xp=20, cooldown_seconds=60)
    await svc.update_config(2, enabled=True, min_xp=20, max_xp=20, cooldown_seconds=60)

    # 1. First eligible message awards XP
    r1 = await svc.award_xp(1, 10, content="Hello world")
    assert r1.awarded is True
    assert r1.total_xp == 20

    # 2. Immediate second different message blocked by cooldown
    clock[0] = 1005.0
    r2 = await svc.award_xp(1, 10, content="Different message")
    assert r2.awarded is False
    assert r2.total_xp == 20

    # 3. Cooldown expiration allows a new, different message
    clock[0] = 1060.0
    r3 = await svc.award_xp(1, 10, content="Another message")
    assert r3.awarded is True
    assert r3.total_xp == 40

    # 4. Identical message blocked after cooldown expiration
    clock[0] = 1125.0
    r4 = await svc.award_xp(1, 10, content="Another message")
    assert r4.awarded is False

    # 5. Normalized duplicate content (case and whitespace variations)
    r5 = await svc.award_xp(1, 10, content="  ANOTHER   message  ")
    assert r5.awarded is False

    # 6. Different users and different guilds remain isolated
    r_other_user = await svc.award_xp(1, 20, content="Another message")
    r_other_guild = await svc.award_xp(2, 10, content="Another message")
    assert r_other_user.awarded is True
    assert r_other_guild.awarded is True

    # 7. Concurrent message processing cannot bypass cooldown
    clock[0] = 1200.0
    concurrent_results = await asyncio.gather(
        svc.award_xp(1, 30, content="Concurrent A"),
        svc.award_xp(1, 30, content="Concurrent B"),
        svc.award_xp(1, 30, content="Concurrent C"),
    )
    assert sum(1 for res in concurrent_results if res.awarded) == 1

    # 8. LRU cache eviction does not break cooldown enforcement
    clock[0] = 1210.0
    # (1, 10) was evicted when (1, 20), (2, 10), (1, 30) were added (max_cache_entries=2)
    # Cooldown for (1, 30) is still enforced in SQLite even if evicted
    await svc.award_xp(1, 40, content="Evict A")
    await svc.award_xp(1, 50, content="Evict B")
    r_after_evict = await svc.award_xp(1, 30, content="Post-evict message")
    assert r_after_evict.awarded is False

    await db.close()


    await bot.close()


@pytest.mark.asyncio
async def test_recent_messages_lru_eviction_and_capacity(tmp_path: Path) -> None:
    db = Database(tmp_path / "lvl_lru.db")
    await db.connect()
    await db.initialize()
    svc = LevelingService(db, max_cache_entries=2)
    await svc.update_config(1, enabled=True, min_xp=10, max_xp=10, cooldown_seconds=0)

    await svc.award_xp(1, 10, content="alpha")
    await svc.award_xp(1, 11, content="beta")
    # Touch (1, 10) so (1, 11) becomes least-recently-used
    assert (await svc.award_xp(1, 10, content="alpha")).awarded is False

    # Adding (1, 12) evicts (1, 11), keeping (1, 10)
    await svc.award_xp(1, 12, content="gamma")
    assert len(svc._recent_messages) == 2
    assert (1, 10) in svc._recent_messages
    assert (1, 11) not in svc._recent_messages
    assert (1, 12) in svc._recent_messages

    await db.close()


@pytest.mark.asyncio
async def test_cooldown_and_duplicate_protection_deterministic(tmp_path: Path) -> None:
    db = Database(tmp_path / "leveling_det.db")
    await db.connect()
    await db.initialize()

    clock = [1000.0]
    svc = LevelingService(db, max_cache_entries=2, now_fn=lambda: clock[0])
    await svc.update_config(1, enabled=True, min_xp=20, max_xp=20, cooldown_seconds=60)
    await svc.update_config(2, enabled=True, min_xp=20, max_xp=20, cooldown_seconds=60)

    # 1. First eligible message awards XP
    r1 = await svc.award_xp(1, 10, content="Hello world")
    assert r1.awarded is True
    assert r1.total_xp == 20

    # 2. Immediate second different message blocked by cooldown
    clock[0] = 1005.0
    r2 = await svc.award_xp(1, 10, content="Different message")
    assert r2.awarded is False
    assert r2.total_xp == 20

    # 3. Cooldown expiration allows a new, different message
    clock[0] = 1060.0
    r3 = await svc.award_xp(1, 10, content="Another message")
    assert r3.awarded is True
    assert r3.total_xp == 40

    # 4. Identical message blocked after cooldown expiration
    clock[0] = 1125.0
    r4 = await svc.award_xp(1, 10, content="Another message")
    assert r4.awarded is False

    # 5. Normalized duplicate content (case and whitespace variations)
    r5 = await svc.award_xp(1, 10, content="  ANOTHER   message  ")
    assert r5.awarded is False

    # 6. Different users and different guilds remain isolated
    r_other_user = await svc.award_xp(1, 20, content="Another message")
    r_other_guild = await svc.award_xp(2, 10, content="Another message")
    assert r_other_user.awarded is True
    assert r_other_guild.awarded is True

    # 7. Concurrent message processing cannot bypass cooldown
    clock[0] = 1200.0
    concurrent_results = await asyncio.gather(
        svc.award_xp(1, 30, content="Concurrent A"),
        svc.award_xp(1, 30, content="Concurrent B"),
        svc.award_xp(1, 30, content="Concurrent C"),
    )
    assert sum(1 for res in concurrent_results if res.awarded) == 1

    # 8. LRU cache eviction does not break cooldown enforcement
    clock[0] = 1210.0
    # (1, 10) was evicted when (1, 20), (2, 10), (1, 30) were added (max_cache_entries=2)
    # Cooldown for (1, 30) is still enforced in SQLite even if evicted
    await svc.award_xp(1, 40, content="Evict A")
    await svc.award_xp(1, 50, content="Evict B")
    r_after_evict = await svc.award_xp(1, 30, content="Post-evict message")
    assert r_after_evict.awarded is False

    await db.close()


def test_xp_progress_bar_formatting() -> None:
    from tsukina.cogs.leveling.cog import Leveling

    # Level 0, zero progress
    bar, cur, req, pct, rem = Leveling.format_xp_progress(0, 0)
    assert bar == "⬛" * 10
    assert (cur, req, pct, rem) == (0, 100, 0, 100)

    # Level 0, 50% progress
    bar, cur, req, pct, rem = Leveling.format_xp_progress(50, 0)
    assert bar == "🟪" * 5 + "⬛" * 5
    assert (cur, req, pct, rem) == (50, 100, 50, 50)

    # Exact level-up boundary (Level 1 at 100 XP)
    bar, cur, req, pct, rem = Leveling.format_xp_progress(100, 1)
    assert bar == "⬛" * 10
    assert (cur, req, pct, rem) == (0, 155, 0, 155)

    # Level 1 partial progress
    bar, cur, req, pct, rem = Leveling.format_xp_progress(162, 1)
    assert len(bar) == 10
    assert bar.startswith("🟪" * 4)
    assert (cur, req, pct, rem) == (62, 155, 40, 93)

    # High XP value
    bar, cur, req, pct, rem = Leveling.format_xp_progress(10_000_000, level_from_xp(10_000_000))
    assert len(bar) == 10
    assert 0 <= pct <= 100
    assert rem >= 0
